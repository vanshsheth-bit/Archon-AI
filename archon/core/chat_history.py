"""Durable conversation memory for agents, kept alongside the books (DATABASE_URL)."""

import sqlite3
from pathlib import Path

from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy.engine import make_url

from archon.core.config import get_settings


def sqlite_history_path(books_path: str | None) -> str:
    """archon.db -> archon_chat_history.db; an in-memory books DB gets in-memory history."""
    if not books_path or books_path == ":memory:":
        return ":memory:"
    path = Path(books_path)
    return str(path.with_name(f"{path.stem}_chat_history{path.suffix or '.db'}"))


def make_checkpointer(database_url: str | None = None) -> BaseCheckpointSaver:
    url = make_url(database_url or get_settings().database_url)
    if url.get_backend_name() == "sqlite":
        from langgraph.checkpoint.sqlite import SqliteSaver

        # A sibling file, not the books' file: SQLite allows one writer per file, and LangGraph saves
        # history in the background while tools are writing invoices.
        path = sqlite_history_path(url.database)
        # One connection shared across request threads; SqliteSaver serialises access with its own lock.
        saver = SqliteSaver(sqlite3.connect(path, check_same_thread=False))
    elif url.get_backend_name() == "postgresql":
        import psycopg  # pip install "archon-ai[postgres]"
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row

        conn_str = url.set(drivername="postgresql").render_as_string(hide_password=False)
        saver = PostgresSaver(psycopg.connect(conn_str, autocommit=True, prepare_threshold=0, row_factory=dict_row))
    else:
        raise ValueError(f"No chat-history store for database backend {url.get_backend_name()!r}")
    saver.setup()
    return saver
