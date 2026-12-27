"""Database engine, session factory and idempotent initialization.

Local development defaults to sqlite:///twiggy.db. Serverless platforms such as
Vercel mount the app read-only, so when DATABASE_URL is unset and the project
directory is not writable we fall back to a SQLite file in the temp directory.
For durable, shared state across serverless instances, set DATABASE_URL to a
managed PostgreSQL database (e.g. Neon or Supabase).
"""
import os
import tempfile
import threading
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SQLITE = ROOT / "twiggy.db"


def _default_url() -> str:
    # /var/task is read-only on Vercel; SQLite cannot open a DB file there.
    if os.getenv("VERCEL") or not os.access(DEFAULT_SQLITE.parent, os.W_OK):
        return f"sqlite:///{Path(tempfile.gettempdir()) / 'twiggy.db'}"
    return f"sqlite:///{DEFAULT_SQLITE}"


url = os.getenv("DATABASE_URL") or _default_url()
# Neon gives "postgresql://..."; tell SQLAlchemy to use psycopg 3.
if url.startswith("postgresql://"):
    url = url.replace("postgresql://", "postgresql+psycopg://", 1)

connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
engine = create_engine(url, pool_pre_ping=True, connect_args=connect_args)

_init_lock = threading.Lock()
_initialized = False


def init_db() -> None:
    """Create tables and seed the catalogue once per process (idempotent)."""
    global _initialized
    if _initialized:
        return
    with _init_lock:
        if _initialized:
            return
        from app.db.models import Base, Dish, Restaurant
        from app.db.seed import seed_missing

        Base.metadata.create_all(engine)
        raw_session = sessionmaker(engine, expire_on_commit=False)
        with raw_session() as db:
            with db.begin():
                seed_missing(db, Restaurant, "restaurants.json")
                seed_missing(db, Dish, "dishes.json")
        _initialized = True


class _InitSessionMaker(sessionmaker):
    """Ensure schema + catalogue exist before any session touches the DB."""

    def __call__(self, **local_kw):
        init_db()
        return super().__call__(**local_kw)


SessionLocal = _InitSessionMaker(bind=engine, expire_on_commit=False)
