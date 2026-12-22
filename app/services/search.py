"""Backwards-compatible re-export; the implementation lives in catalog.py."""
from app.services.catalog import search_dishes

__all__ = ["search_dishes"]
