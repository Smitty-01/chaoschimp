"""Loopback-only control API. No Docker client in this process."""

import json
from dataclasses import asdict
from typing import Literal
from urllib.parse import parse_qs
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Request as FastAPIRequest
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .dashboard import (
    redirect_with_notice,
    render_compare,
    render_run_detail,
    render_run_list,
    sanitize_report,
)
from .domain import AWS_V1, PROFILES, V1
from .fixtures import FIXTURES
from .storage import Ledger, Conflict, sql


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: Literal["single-instance-loss-v1", "two-instance-loss-v1"]
    mode: Literal["replay", "local", "aws"]
    fixture: str | None = None

    @model_validator(mode="after")
    def validate_fixture(self):
        if self.mode == "replay":
            if self.profile != V1.name:
                raise ValueError("Replay requires single-instance-loss-v1")
            if self.fixture not in FIXTURES:
                raise ValueError("Choose a known fixture")
        else:
            if "fixture" in self.model_fields_set:
                raise ValueError("Fixtures require replay mode")
            expected = AWS_V1.name if self.mode == "aws" else V1.name
            if self.profile != expected:
                raise ValueError(f"{self.mode} mode requires {expected}")
        return self


def create_app(db=None, allow_aws=False):
    db = db or Ledger()
    app = FastAPI(title="ResilienceLab")
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    def lookup(rid):
        try:
            return db.read(rid)
        except KeyError:
            raise HTTPException(404, "Unknown run")

    def status(row):
        return dict(
            run_id=row["id"],
            status_url="/runs/" + row["id"],
            profile=row["profile"]["name"],
            metrics=row["state"].get("metrics", {}),
            **{
                k: row[k]
                for k in (
                    "phase",
                    "mode",
                    "fixture",
                    "stop",
                    "heartbeat",
                    "verdict",
                    "created",
                    "finished",
                )
            },
        )

    @app.get("/profiles")
    def profiles():
        return [asdict(p) for p in PROFILES.values()]

    @app.post("/runs", status_code=202)
    def submit(
        body: Request, idempotency_key: str = Header(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    ):
        if body.mode == "aws" and not allow_aws:
            raise HTTPException(422, "AWS mode is disabled")
        try:
            rid = db.submit(idempotency_key, body.model_dump())
        except Conflict as exc:
            raise HTTPException(409, str(exc))
        return status(lookup(rid))

    @app.get("/runs")
    def history():
        with db.engine.connect() as c:
            return [
                status(db.read(rid, c))
                for rid in sql(
                    c, "SELECT id FROM runs ORDER BY created DESC LIMIT 100"
                ).scalars()
            ]

    @app.get("/runs/{rid}")
    def get_run(rid: str):
        return status(lookup(rid))

    @app.get("/runs/{rid}/events")
    def events(rid: str, after: int = Query(0, ge=0)):
        lookup(rid)
        with db.engine.connect() as c:
            return [
                dict(row, payload=json.loads(row["payload"]))
                for row in sql(
                    c,
                    "SELECT * FROM events WHERE run_id=:rid AND seq>:after ORDER BY seq",
                    rid=rid,
                    after=after,
                ).mappings()
            ]

    @app.post("/runs/{rid}/stop")
    def stop(rid: str):
        lookup(rid)
        return status(db.stop(rid))

    @app.get("/runs/{rid}/report")
    def report(rid: str):
        lookup(rid)
        with db.engine.connect() as c:
            data = sql(
                c, "SELECT data FROM reports WHERE run_id=:rid", rid=rid
            ).scalar()
            if not data:
                raise HTTPException(409, "Report pending")
            return json.loads(data)

    @app.get("/runs/{rid}/report/sanitized")
    def sanitized_report(rid: str):
        clean = sanitize_report(report(rid))
        return JSONResponse(
            clean,
            headers={
                "Content-Disposition": f'attachment; filename="{rid}-sanitized.json"'
            },
        )

    def _read_report(rid: str, conn):
        data = sql(conn, "SELECT data FROM reports WHERE run_id=:rid", rid=rid).scalar()
        return json.loads(data) if data else None

    @app.get("/", response_class=HTMLResponse)
    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard_runs(notice: str | None = None):
        with db.engine.connect() as c:
            runs = [
                status(db.read(rid, c))
                for rid in sql(
                    c, "SELECT id FROM runs ORDER BY created DESC LIMIT 100"
                ).scalars()
            ]
            reports = {}
            for row in runs:
                rep = _read_report(row["run_id"], c)
                if rep:
                    reports[row["run_id"]] = rep
        return render_run_list(
            runs,
            reports,
            sorted(FIXTURES),
            rendered_at=db.clock().isoformat(),
            notice=notice,
        )

    @app.post("/dashboard/replay")
    async def dashboard_replay(request: FastAPIRequest):
        raw = parse_qs((await request.body()).decode("utf8"))
        fixture = (raw.get("fixture") or [""])[0]
        if fixture not in FIXTURES:
            return RedirectResponse(
                redirect_with_notice("/dashboard", "Unknown replay fixture"),
                status_code=303,
            )
        try:
            rid = db.submit(
                "ui-" + uuid4().hex,
                {"profile": V1.name, "mode": "replay", "fixture": fixture},
            )
        except Conflict as exc:
            return RedirectResponse(
                redirect_with_notice("/dashboard", str(exc)), status_code=303
            )
        return RedirectResponse(f"/dashboard/runs/{rid}", status_code=303)

    @app.get("/dashboard/runs/{rid}", response_class=HTMLResponse)
    def dashboard_detail(rid: str):
        row = status(lookup(rid))
        with db.engine.connect() as c:
            rep = _read_report(rid, c)
            evts = [
                dict(r, payload=json.loads(r["payload"]))
                for r in sql(
                    c, "SELECT * FROM events WHERE run_id=:rid ORDER BY seq", rid=rid
                ).mappings()
            ]
        health_path = db.root / rid / "health.jsonl"
        health_rows = (
            [
                json.loads(line)
                for line in health_path.read_text(encoding="utf8").splitlines()
                if line.strip()
            ]
            if health_path.exists()
            else []
        )
        return render_run_detail(
            row, rep, evts, health_rows, rendered_at=db.clock().isoformat()
        )

    @app.get("/dashboard/compare", response_class=HTMLResponse)
    def dashboard_compare(runs: list[str] | None = Query(default=None)):
        entries = []
        with db.engine.connect() as c:
            ids = (
                runs
                if runs
                else list(
                    sql(
                        c,
                        "SELECT id FROM runs WHERE phase='FINISHED' ORDER BY created DESC LIMIT 4",
                    ).scalars()
                )
            )
            for rid in ids:
                try:
                    row = db.read(rid, c)
                except KeyError:
                    raise HTTPException(404, "Unknown run")
                rep = _read_report(rid, c)
                if rep:
                    entries.append({"row": row, "report": rep})
        return render_compare(entries, rendered_at=db.clock().isoformat())

    return app
