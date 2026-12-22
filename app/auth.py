"""Authentication helpers and FastAPI dependencies.

Only the SHA-256 hash of a bearer token is ever stored in the database.
Password hashing uses bcrypt directly (no passlib version quirks).
"""
import hashlib
import secrets

import bcrypt
from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import SessionLocal


def get_db() -> Session:
    with SessionLocal() as db:
        yield db


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def get_current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    """Resolve the bearer token for both REST routes and MCP tools."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(None, 1)[1].strip()
    user = db.scalar(select(User).where(User.token_hash == token_hash(token)))
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid bearer token")
    return user


def get_profile(db: Session, user: User):
    return user.profile
