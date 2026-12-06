"""SQLite queue of outbound messages waiting for Viper to pull.

PythonAnywhere can run more than one web worker, and a Bash command can write
the same file at the same time. Each call opens its own connection, takes
``BEGIN IMMEDIATE``, and sets a busy timeout so those writers wait instead of
corrupting the queue. Delivered rows stay in the file and are not listed again.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from pythonanywhere_bot.messages import utc_now_iso

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    delivered_at TEXT
)
"""


def enqueue(path: Path, message: dict[str, Any]) -> int:
    """Append one validated message. Returns its stable id."""
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    conn = _connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.execute(
                "INSERT INTO outbox (body, created_at) VALUES (?, ?)",
                (body, utc_now_iso()),
            )
            row_id = int(cursor.lastrowid)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    return row_id


def list_pending(path: Path, limit: int) -> list[dict[str, Any]]:
    """Pending messages, oldest id first. Each item is ``{id, message}``."""
    if limit < 1:
        return []
    conn = _connect(path)
    try:
        rows = conn.execute(
            """
            SELECT id, body FROM outbox
            WHERE delivered_at IS NULL
            ORDER BY id ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    return [{"id": int(row["id"]), "message": json.loads(row["body"])} for row in rows]


def ack(path: Path, ids: list[int]) -> None:
    """Mark these ids delivered. Missing or already-delivered ids are ignored."""
    if not ids:
        return
    delivered_at = utc_now_iso()
    conn = _connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                """
                UPDATE outbox
                SET delivered_at = ?
                WHERE id = ? AND delivered_at IS NULL
                """,
                [(delivered_at, message_id) for message_id in ids],
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute(_SCHEMA)
    return conn
