"""Build an immutable, synthetic route catalog into the AMI bundle."""

from pathlib import Path
import sqlite3


def seed(path: Path):
    if path.exists():
        raise FileExistsError(path)
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE flights(id TEXT PRIMARY KEY, origin TEXT, destination TEXT, available_seats INTEGER)"
        )
        conn.execute("INSERT INTO flights VALUES ('LAB101','BOM','DEL',42)")
    conn.close()


if __name__ == "__main__":
    seed(Path("flight_api/flights.db"))
