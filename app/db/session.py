import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

url = os.getenv("DATABASE_URL", "sqlite:///twiggy.db")
# Neon gives "postgresql://..."; tell SQLAlchemy to use psycopg 3.
if url.startswith("postgresql://"):
    url = url.replace("postgresql://", "postgresql+psycopg://", 1)

engine = create_engine(url, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)
