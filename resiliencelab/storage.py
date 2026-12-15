"""Single-operator SQLite ledger. All writers use short, serialized transactions."""

import hashlib
import json
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text, URL
from .domain import AWS_V1, PROFILES, V1

ROOT = Path("artifacts/control")
LEASE = 90


def utc():
    return datetime.now(UTC)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class Conflict(Exception):
    pass


class LostLease(Exception):
    pass


def sql(conn, statement, **kw):
    return conn.execute(text(statement), kw)


def record(conn, rid, event, at, **payload):
    sql(
        conn,
        """INSERT INTO events SELECT :rid,coalesce(max(seq),0)+1,:event,:at,:data
        FROM events WHERE run_id=:rid""",
        rid=rid,
        event=event,
        at=at,
        data=json.dumps(payload),
    )


class Ledger:
    def __init__(self, root=ROOT, clock=utc):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.engine = create_engine(
            URL.create("sqlite", database=str(self.root / "ledger.sqlite"))
        )
        with self.transaction() as conn:
            from .migration import upgrade

            upgrade(conn)

    @contextmanager
    def transaction(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            yield conn

    def submit(self, key, body):
        with self.transaction() as c:
            row = (
                sql(c, "SELECT * FROM runs WHERE request_key=:key", key=key)
                .mappings()
                .first()
            )
            if row:
                if row["digest"] != digest(body):
                    raise Conflict("Key already used for another request")
                return row["id"]
            if sql(c, "SELECT 1 FROM runs WHERE phase!='FINISHED'").first():
                raise Conflict("A run is active")
            if sql(
                c,
                "SELECT 1 FROM environment_leases WHERE environment=:mode AND quarantine=1",
                mode=body["mode"],
            ).first():
                raise Conflict("Environment requires reconciliation")
            rid = "run_" + uuid4().hex
            stamp = self.clock().isoformat()
            profile_name = body.get("profile") or (
                AWS_V1.name if body["mode"] == "aws" else V1.name
            )
            sql(
                c,
                """INSERT INTO runs(id,request_key,digest,mode,fixture,profile,phase,created)
                VALUES(:id,:key,:digest,:mode,:fixture,:profile,'QUEUED',:stamp)""",
                id=rid,
                key=key,
                digest=digest(body),
                mode=body["mode"],
                fixture=body.get("fixture"),
                profile=json.dumps(asdict(PROFILES[profile_name])),
                stamp=stamp,
            )
            record(c, rid, "QUEUED", stamp)
            return rid

    def read(self, rid, c=None):
        if c is None:
            with self.engine.connect() as reader:
                return self.read(rid, reader)
        row = sql(c, "SELECT * FROM runs WHERE id=:id", id=rid).mappings().first()
        if not row:
            raise KeyError(rid)
        return dict(
            row, profile=json.loads(row["profile"]), state=json.loads(row["state"])
        )

    def stop(self, rid):
        with self.transaction() as c:
            row = self.read(rid, c)
            if not row["stop"] and row["phase"] not in ("FINALIZING", "FINISHED"):
                sql(c, "UPDATE runs SET stop=1 WHERE id=:id", id=rid)
                record(c, rid, "STOP_REQUESTED", self.clock().isoformat())
            return self.read(rid, c)

    def claim(self, local=False, aws=False):
        with self.transaction() as c:
            row = (
                sql(c, "SELECT id,mode FROM runs WHERE phase!='FINISHED'")
                .mappings()
                .first()
            )
            if (
                not row
                or (row["mode"] == "local" and not local)
                or (row["mode"] == "aws" and not aws)
            ):
                return
            now = self.clock()
            fence = sql(
                c,
                """INSERT INTO environment_leases VALUES(:mode,:id,:until,1,0)
              ON CONFLICT(environment) DO UPDATE SET owner=:id,expires=:until,version=version+1
              WHERE expires<=:now AND quarantine=0 AND (owner IS NULL OR owner=:id)
              RETURNING version""",
                **row,
                until=(now + timedelta(seconds=LEASE)).isoformat(),
                now=now.isoformat(),
            ).scalar()
            if fence:
                return Job(self, row["id"], row["mode"], fence)


class Job:
    def __init__(self, db, rid, mode, fence):
        self.db, self.id, self.mode, self.fence = db, rid, mode, fence
        self.path = db.root / rid
        self.path.mkdir(exist_ok=True)

    def read(self):
        return self.db.read(self.id)

    def checkpoint(
        self,
        phase=None,
        *,
        intent=None,
        receipt=None,
        report=None,
        files=None,
        **updates,
    ):
        with self.db.transaction() as c:
            now = self.db.clock()
            stamp = now.isoformat()
            final = phase == "FINISHED"
            if not sql(
                c,
                """UPDATE environment_leases SET expires=:until,owner=:owner,quarantine=:q
                WHERE owner=:rid AND version=:version AND expires>:stamp""",
                until=stamp if final else (now + timedelta(seconds=LEASE)).isoformat(),
                owner=None if final else self.id,
                rid=self.id,
                version=self.fence,
                stamp=stamp,
                q=int(final and report["cleanup"] != "COMPLETE"),
            ).rowcount:
                raise LostLease
            row = self.db.read(self.id, c)
            state = row["state"]
            state.update(updates)
            if phase == "FINALIZING" and row["stop"]:
                state["stop_reason"] = state.get("stop_reason") or "Operator stop"
            if final and row["phase"] != "FINALIZING":
                raise Conflict("Finalization required")
            if intent:
                if row["stop"]:
                    return row
                state["intent"] = intent
                sql(
                    c,
                    "INSERT INTO actions(run_id,ordinal,token,target,submitted,status) VALUES(:id,1,:token,:target,:submitted,'INTENT')",
                    id=self.id,
                    **intent,
                )
            if receipt:
                state["receipt"] = receipt
                sql(
                    c,
                    "UPDATE actions SET external_id=:external,status=:status,started=:started WHERE run_id=:id",
                    id=self.id,
                    **receipt,
                )
            if phase and phase != row["phase"]:
                record(
                    c,
                    self.id,
                    phase,
                    stamp,
                    **({"delay_s": state.get("delay_s")} if intent else {}),
                )
            if updates.get("restoring"):
                record(c, self.id, "REPLACEMENT_REQUESTED", stamp)
            if updates.get("restored"):
                record(c, self.id, "REPLACEMENT_RECONCILED", stamp)
            if final:
                sql(
                    c,
                    "INSERT INTO reports VALUES(:rid,:data)",
                    rid=self.id,
                    data=json.dumps(report),
                )
                for file in files:
                    sql(
                        c,
                        "INSERT INTO evidence VALUES(:rid,:path,1,:sha,:count,:errors)",
                        rid=self.id,
                        **file,
                    )
            sql(
                c,
                """UPDATE runs SET state=:data,phase=:phase,heartbeat=:stamp,verdict=:verdict,
                finished=:finished WHERE id=:id""",
                id=self.id,
                data=json.dumps(state),
                phase=phase or row["phase"],
                stamp=stamp,
                verdict=report["verdict"] if final else None,
                finished=stamp if final else None,
            )
            return self.db.read(self.id, c)
