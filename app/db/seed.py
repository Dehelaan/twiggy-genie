"""Load the dataset. Safe to run more than once.

Usage (from the project root): python -m app.db.seed
"""
import json
from pathlib import Path

from sqlalchemy import func, select

from app.db.models import Base, Dish, Restaurant
from app.db.session import SessionLocal, engine

DATA = Path(__file__).resolve().parents[2] / "data"


def upsert(session, model, filename: str) -> None:
    rows = json.loads((DATA / filename).read_text(encoding="utf-8"))
    # Preload so merge() does not query the database once per row.
    existing = session.scalars(select(model)).all()
    for row in rows:
        session.merge(model(**row))
    session.flush()
    del existing


def seed_missing(session, model, filename: str) -> None:
    """Populate a catalogue table only when it is empty.

    Used on serverless cold starts so a freshly provisioned Postgres database
    or an ephemeral /tmp SQLite file has the full catalogue without rewriting
    existing rows on every request.
    """
    if session.scalar(select(func.count()).select_from(model)) == 0:
        upsert(session, model, filename)


def main() -> None:
    Base.metadata.create_all(engine)
    with SessionLocal.begin() as session:
        upsert(session, Restaurant, "restaurants.json")
        upsert(session, Dish, "dishes.json")
    with SessionLocal() as session:
        for model in (Restaurant, Dish):
            count = session.scalar(select(func.count()).select_from(model))
            print(f"{model.__tablename__}: {count}")


if __name__ == "__main__":
    main()
