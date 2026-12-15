from contextlib import asynccontextmanager
import os
from pathlib import Path
from socket import gethostname
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError


class Flight(BaseModel):
    id: str
    origin: str
    destination: str
    available_seats: int


class Search(BaseModel):
    flights: list[Flight]


Code = Annotated[str, Query(pattern="^[A-Z]{3}$")]
SEARCH = text("""SELECT id, origin, destination, available_seats FROM flights
WHERE origin=:origin AND destination=:destination ORDER BY id""")


def make_engine():
    store=os.getenv("FLIGHT_STORE","postgres")
    if store=="sandbox":
        path=Path(__file__).with_name("flights.db")
        return create_engine(f"sqlite+pysqlite:///file:{path.as_posix()}?mode=ro&immutable=1&uri=true")
    if store!="postgres":
        raise ValueError("Unsupported flight store")
    return create_engine(
        "postgresql+psycopg://lab@db/lab",
        pool_size=4,
        max_overflow=0,
        pool_timeout=0.25,
        connect_args={"connect_timeout": 2, "options": "-c statement_timeout=750"},
    )


@asynccontextmanager
async def lifespan(app):
    app.state.engine = make_engine()
    app.state.ready = True
    try:
        yield
    finally:
        app.state.ready = False
        app.state.engine.dispose()


app = FastAPI(lifespan=lifespan)
app.state.ready = False


@app.get("/health/live")
def live():
    return {"status": "live", "replica": gethostname()}


@app.get("/health/ready")
def ready():
    if not app.state.ready:
        raise HTTPException(503, "starting")
    return {"status": "ready", "replica": gethostname()}


@app.get("/flights")
def flights(origin: Code, destination: Code, response: Response) -> Search:
    response.headers["X-Replica"] = gethostname()
    try:
        with app.state.engine.connect() as conn:
            rows = (
                conn.execute(SEARCH, {"origin": origin, "destination": destination})
                .mappings()
                .all()
            )
            return Search(flights=[Flight(**row) for row in rows])
    except SQLAlchemyError as exc:
        if getattr(getattr(exc, "orig", None), "sqlstate", None) == "57014":
            raise HTTPException(504, "database timeout") from exc
        raise HTTPException(503, "database unavailable") from exc
