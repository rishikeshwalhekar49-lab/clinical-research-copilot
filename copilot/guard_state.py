"""What each user has already been told, in SQLite, so a new chat or a restart does not reset the guard.

Cohorts are kept as short hashes of pseudonyms (as cdp's guard log does): enough to compare
groups of patients, with no clinical data. The file still belongs on the server only.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS answered (
    id          INTEGER PRIMARY KEY,
    user_id     TEXT NOT NULL,
    answered_at TEXT NOT NULL,
    spec        TEXT NOT NULL,
    cohort      BLOB NOT NULL      -- 6 bytes per patient hash
);
CREATE INDEX IF NOT EXISTS ix_answered_user ON answered(user_id);
CREATE TABLE IF NOT EXISTS vetoed (
    user_id     TEXT NOT NULL,
    spec_key    TEXT NOT NULL,
    vetoed_at   TEXT NOT NULL,
    reason      TEXT NOT NULL,
    PRIMARY KEY (user_id, spec_key)
);
"""
HASH_BYTES = 6


def store_fingerprint(store: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for (pid,) in store.execute("SELECT patient_id FROM patients ORDER BY patient_id"):
        digest.update(pid.encode())
    return digest.hexdigest()


class GuardState:
    def __init__(self, path: Path | str, fingerprint: str):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, timeout=30, check_same_thread=False, isolation_level=None)
        self._db.executescript(SCHEMA)
        self._db.execute("INSERT OR IGNORE INTO meta VALUES ('store', ?)", (fingerprint,))
        if self._db.execute("SELECT value FROM meta WHERE key = 'store'").fetchone()[0] != fingerprint:
            self._db.close()
            # With other pseudonyms every old cohort would look unrelated, and the guard would pass anything.
            raise RuntimeError(f"{path} belongs to a different patient store (was the secret key changed?)")

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def exclusive(self):
        """One request at a time from reading the history to recording the answer, across threads and processes."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def history(self, user: str) -> list[tuple[frozenset, dict]]:
        rows = self._db.execute("SELECT cohort, spec FROM answered WHERE user_id = ? ORDER BY id", (user,)).fetchall()
        return [(_unpack(cohort), json.loads(spec)) for cohort, spec in rows]

    def asked(self, user: str) -> list[dict]:
        """The filters this user got a count for, oldest first."""
        rows = self._db.execute("SELECT spec FROM answered WHERE user_id = ? ORDER BY id", (user,))
        return [json.loads(spec) for (spec,) in rows.fetchall()]

    def veto(self, user: str, key: str, reason: str) -> None:
        with self.exclusive():
            self._db.execute("INSERT OR IGNORE INTO vetoed VALUES (?, ?, ?, ?)", (user, key, _now(), reason))

    def vetoed(self, user: str, key: str) -> str | None:
        """Why the Guardian refused this question to this user before, if it did."""
        row = self._db.execute("SELECT reason FROM vetoed WHERE user_id = ? AND spec_key = ?", (user, key)).fetchone()
        return row and row[0]

    def remember(self, user: str, cohort: frozenset, spec: dict) -> None:
        self._db.execute("INSERT INTO answered (user_id, answered_at, spec, cohort) VALUES (?, ?, ?, ?)",
                         (user, _now(), json.dumps(spec, sort_keys=True), _pack(cohort)))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pack(cohort: frozenset) -> bytes:
    return b"".join(bytes.fromhex(h) for h in sorted(cohort))


def _unpack(blob: bytes) -> frozenset:
    return frozenset(blob[i:i + HASH_BYTES].hex() for i in range(0, len(blob), HASH_BYTES))
