"""Initial Alembic migration for the local ledger."""

from alembic.migration import MigrationContext
from alembic.operations import Operations


def upgrade(conn):
    context = MigrationContext.configure(conn)
    revision = context.get_current_revision()
    if revision == "0001":
        return
    if revision:
        raise RuntimeError("Unknown ledger revision")
    op = Operations(context)
    op.execute("""CREATE TABLE runs(id TEXT PRIMARY KEY,request_key TEXT UNIQUE NOT NULL,
      digest TEXT, mode TEXT,fixture TEXT,profile TEXT,git_sha TEXT,phase TEXT,verdict TEXT,
      stop INTEGER DEFAULT 0,heartbeat TEXT,created TEXT,finished TEXT,state TEXT DEFAULT '{}')""")
    op.execute("""CREATE TABLE environment_leases(environment TEXT PRIMARY KEY,owner TEXT,
      expires TEXT,version INTEGER,quarantine INTEGER)""")
    op.execute("""CREATE TABLE actions(run_id TEXT,ordinal INTEGER,token TEXT UNIQUE,target TEXT,
      submitted TEXT,status TEXT,external_id TEXT,started TEXT,PRIMARY KEY(run_id,ordinal))""")
    op.execute("""CREATE TABLE events(run_id TEXT,seq INTEGER,event TEXT,at TEXT,payload TEXT,
      PRIMARY KEY(run_id,seq))""")
    op.execute("""CREATE TABLE evidence(run_id TEXT,path TEXT,schema_version INTEGER,sha256 TEXT,
      item_count INTEGER,errors TEXT,PRIMARY KEY(run_id,path))""")
    op.execute("CREATE TABLE reports(run_id TEXT PRIMARY KEY,data TEXT)")
    op.execute("CREATE TABLE alembic_version(version_num VARCHAR(32) PRIMARY KEY)")
    op.execute("INSERT INTO alembic_version VALUES ('0001')")
