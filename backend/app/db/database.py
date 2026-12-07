from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from app.core.config import settings

connect_args = {}
if settings.DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False}

engine = create_engine(settings.DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False)

Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Schema guards (run at startup) ─────────────────────────────────
_AUDIT_COLUMNS = {"seq": "INTEGER", "prev_hash": "VARCHAR DEFAULT ''", "hash": "VARCHAR DEFAULT ''"}


def ensure_schema() -> None:
    """Bring an existing SQLite file up to date and make the audit trail
    append-only. Where this operates: in the database itself, so even code
    that bypasses the API cannot edit or delete an audit record.
    Other databases get the same rule from a migration (planned with the
    managed database)."""
    from sqlalchemy import inspect, text
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as conn:
        tables = inspect(conn).get_table_names()
        if "agent_events" not in tables:
            return
        have = {c["name"] for c in inspect(conn).get_columns("agent_events")}
        for name, ddl in _AUDIT_COLUMNS.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE agent_events ADD COLUMN {name} {ddl}"))
        conn.execute(text(
            "CREATE TRIGGER IF NOT EXISTS agent_events_no_update BEFORE UPDATE ON agent_events "
            "BEGIN SELECT RAISE(ABORT, 'agent_events is append-only'); END"))
        conn.execute(text(
            "CREATE TRIGGER IF NOT EXISTS agent_events_no_delete BEFORE DELETE ON agent_events "
            "BEGIN SELECT RAISE(ABORT, 'agent_events is append-only'); END"))


def audit_is_append_only() -> bool:
    from sqlalchemy import text
    if engine.dialect.name != "sqlite":
        return False
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='agent_events'")).fetchall()
    return {r[0] for r in rows} >= {"agent_events_no_update", "agent_events_no_delete"}
