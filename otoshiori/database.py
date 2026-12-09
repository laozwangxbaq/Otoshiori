"""Compatibility re-export of StorageManager from otoshiori.db."""

from .db import DEFAULT_DB_PATH, DEFAULT_SECRETS_PATH, StorageManager

__all__ = ["DEFAULT_DB_PATH", "DEFAULT_SECRETS_PATH", "StorageManager"]
