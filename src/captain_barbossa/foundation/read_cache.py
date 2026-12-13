"""Disposable, bounded transactional caches for passive panel reads."""

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import contextmanager

from . import store
from .runtime import CaptainError

MAX_BYTES = 32 * 1024 * 1024
VALUE_BYTES = 1024 * 1024
NAMESPACES = 64
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, sqlite3.Error, CaptainError)


def key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def signature(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


class Cache:
    def __init__(self, connection, namespace):
        self.connection = connection
        self.namespace = namespace

    def get(self, name):
        row = self.connection.execute(
            "SELECT value FROM entries WHERE namespace = ? AND name = ?",
            (self.namespace, name),
        ).fetchone()
        if row is None:
            return None
        if len(row[0]) > VALUE_BYTES:
            raise ValueError("Oversized cache value")
        return json.loads(row[0])

    def put(self, name, value):
        encoded = json.dumps(value, separators=(",", ":"))
        if len(encoded.encode()) > VALUE_BYTES:
            raise ValueError("Oversized cache value")
        self.connection.execute(
            "INSERT OR REPLACE INTO entries VALUES (?, ?, ?)",
            (self.namespace, name, encoded),
        )

    def first(self, name):
        return bool(
            self.connection.execute(
                "INSERT OR IGNORE INTO entries VALUES (?, ?, 'null')",
                (self.namespace, name),
            ).rowcount
        )

    def clear(self):
        self.connection.execute("DELETE FROM entries WHERE namespace = ?", (self.namespace,))


@contextmanager
def transaction(namespace):
    """Failures are cache misses to callers; commits are atomic and lock waits are bounded."""
    root = store.state_root().resolve()
    if root.is_relative_to(store.project_root()) or any(
        os.path.lexists(parent / ".git") for parent in (root, *root.parents)
    ):
        raise ValueError("Passive caches must stay outside the checkout")
    directory = store.private_dir(root / "read-cache")
    path = directory / "v1.sqlite3"
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        if os.path.lexists(candidate):
            info = candidate.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError("Unsafe cache file")
            if info.st_size > MAX_BYTES + 65536:
                raise ValueError("Oversized cache file")
    fd = os.open(path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    os.close(fd)
    connection = sqlite3.connect(path, timeout=0.02)
    try:
        connection.execute("PRAGMA trusted_schema = OFF")
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("PRAGMA synchronous = NORMAL")
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        connection.execute(f"PRAGMA max_page_count = {MAX_BYTES // page_size}")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS namespaces (name TEXT PRIMARY KEY, touched REAL)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS entries (namespace TEXT REFERENCES namespaces(name) "
            "ON DELETE CASCADE, name TEXT, value TEXT, PRIMARY KEY(namespace, name)) WITHOUT ROWID"
        )
        connection.execute(
            "INSERT INTO namespaces VALUES (?, julianday('now')) "
            "ON CONFLICT(name) DO UPDATE SET touched = excluded.touched",
            (namespace,),
        )
        connection.execute(
            "DELETE FROM namespaces WHERE name IN "
            "(SELECT name FROM namespaces WHERE name != ? "
            "ORDER BY touched DESC, name LIMIT -1 OFFSET ?)",
            (namespace, NAMESPACES - 1),
        )
        yield Cache(connection, namespace)
        connection.commit()
    finally:
        connection.close()
