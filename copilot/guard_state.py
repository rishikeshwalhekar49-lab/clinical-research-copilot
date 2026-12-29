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
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .limits import Limits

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
-- What each user asked about and what they were told. Asking the same again adds nothing.
CREATE TABLE IF NOT EXISTS decisions (
    id          INTEGER PRIMARY KEY,
    user_id     TEXT NOT NULL,
    decided_at  TEXT NOT NULL,
    spec        TEXT NOT NULL,
    outcome     TEXT NOT NULL,     -- "counted", or the code of the refusal
    count       INTEGER,
    reason      TEXT,
    checked_by  TEXT NOT NULL,
    UNIQUE (user_id, spec, outcome)
);
CREATE TABLE IF NOT EXISTS ai_uses (user_id TEXT NOT NULL, used_at TEXT NOT NULL);
"""
# Every way the history can change. By name, so that online.GuardLog can save a change and repeat it after a restart.
CHANGES = {
    "store": "INSERT OR IGNORE INTO meta VALUES ('store', ?)",
    "answered": "INSERT INTO answered (user_id, answered_at, spec, cohort) VALUES (?, ?, ?, ?)",
    "vetoed": "INSERT OR IGNORE INTO vetoed VALUES (?, ?, ?, ?)",
    "decided": "INSERT OR IGNORE INTO decisions (user_id, decided_at, spec, outcome, count, reason, checked_by) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)",
    "ai_used": "INSERT INTO ai_uses VALUES (?, ?)",
    "ai_given_back": "DELETE FROM ai_uses WHERE rowid = (SELECT MAX(rowid) FROM ai_uses WHERE user_id = ?)",
    "ai_expired": "DELETE FROM ai_uses WHERE used_at <= ?",
}
HASH_BYTES = 6
DAY = timedelta(days=1)


class HistoryDown(RuntimeError):
    """The history can't be read or saved. The message is safe to show."""

    def __init__(self):
        super().__init__("Your privacy history can't be reached right now, and without it nothing is counted. "
                         "Try again in a minute.")


def store_fingerprint(store: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for (pid,) in store.execute("SELECT patient_id FROM patients ORDER BY patient_id"):
        digest.update(pid.encode())
    return digest.hexdigest()


class GuardState:
    def __init__(self, path: Path | str, fingerprint: str, log=None):
        """With a log (see online.GuardLog), the file is only a working copy: use ":memory:"."""
        self._log, self._seen, self._new = log, 0, []
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, timeout=30, check_same_thread=False, isolation_level=None)
        self._db.executescript(SCHEMA)
        with self.exclusive():
            self._change("store", fingerprint)
        if self._db.execute("SELECT value FROM meta WHERE key = 'store'").fetchone()[0] != fingerprint:
            self.close()
            # With other pseudonyms every old cohort would look unrelated, and the guard would pass anything.
            raise RuntimeError(f"{path} belongs to a different patient store (was the secret key changed?)")

    def close(self) -> None:
        self._db.close()
        if self._log:
            self._log.close()

    @contextmanager
    def exclusive(self):
        """One request at a time from reading the history to recording the answer, across threads and processes.
        Can be nested: only the outermost one commits."""
        with self._lock:
            if self._db.in_transaction:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            self._new, seen = [], self._seen
            try:
                if self._log:
                    for seen, name, values in self._log.begin(seen):
                        self._db.execute(CHANGES[name], values)
                yield
                if self._log:
                    seen = self._log.save(self._new) or seen
            except BaseException:
                self._db.execute("ROLLBACK")
                if self._log:
                    self._log.undo()
                raise
            self._db.execute("COMMIT")
            self._seen = seen

    def _change(self, name: str, *values) -> None:
        """Only inside exclusive()."""
        if self._db.execute(CHANGES[name], values).rowcount:
            self._new.append((name, values))

    def history(self, user: str) -> list[tuple[frozenset, dict]]:
        rows = self._db.execute("SELECT cohort, spec FROM answered WHERE user_id = ? ORDER BY id", (user,)).fetchall()
        return [(_unpack(cohort), json.loads(spec)) for cohort, spec in rows]

    def asked(self, user: str) -> list[dict]:
        """The filters this user got a count for, oldest first."""
        rows = self._db.execute("SELECT spec FROM answered WHERE user_id = ? ORDER BY id", (user,))
        return [json.loads(spec) for (spec,) in rows.fetchall()]

    def veto(self, user: str, key: str, reason: str) -> None:
        with self.exclusive():
            self._change("vetoed", user, key, _now(), reason)

    def vetoed(self, user: str, key: str) -> str | None:
        """Why the Guardian refused this question to this user before, if it did."""
        row = self._db.execute("SELECT reason FROM vetoed WHERE user_id = ? AND spec_key = ?", (user, key)).fetchone()
        return row and row[0]

    def remember(self, user: str, cohort: frozenset, spec: dict) -> None:
        with self.exclusive():
            self._change("answered", user, _now(), json.dumps(spec, sort_keys=True), _pack(cohort))

    # ---------------------------------------------------------- what they were told, and how much they used
    def record(self, user: str, key: str, result: dict, checked_by: str) -> None:
        outcome = "counted" if result["ok"] else result["code"]
        with self.exclusive():      # all threads share one connection: without this, another request's rollback would undo it
            self._change("decided", user, _now(), key, outcome, result["count"], result.get("reason"), checked_by)

    def decisions(self, user: str, limit: int) -> list[dict]:
        """Newest first."""
        rows = self._db.execute("SELECT decided_at, spec, outcome, count, reason, checked_by FROM decisions "
                                "WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user, limit)).fetchall()
        return [{"at": at, "spec": json.loads(spec), "outcome": outcome, "count": count, "reason": reason,
                 "checked_by": by} for at, spec, outcome, count, reason, by in rows]

    def groups_today(self, user: str) -> int:
        """How many different groups this user asked about in the last 24 hours."""
        return self._db.execute("SELECT COUNT(DISTINCT spec) FROM decisions WHERE user_id = ? AND decided_at > ?",
                                (user, _now(-DAY))).fetchone()[0]

    def ai_left(self, user: str, limits: Limits) -> tuple[int, str]:
        """How many AI questions this user can still ask, and what stops them after that."""
        mine, everyones = self._db.execute("SELECT COALESCE(SUM(user_id = ?), 0), COUNT(*) FROM ai_uses WHERE used_at > ?",
                                           (user, _now(-DAY))).fetchone()
        own, shared = limits.ai - mine, limits.ai_everyone - everyones
        shared_for_me = max(min(limits.ai_few - mine, shared), shared - limits.ai_kept)
        why = f"you have used your {limits.ai} AI questions for the last 24 hours" if own <= shared_for_me else \
            "today's free AI allowance is used up" if shared <= 0 else \
            "today's free AI allowance is nearly used up, and the rest is kept for visitors who asked less"
        return max(0, min(own, shared_for_me)), why

    def take_ai(self, user: str, limits: Limits) -> str | None:
        """Use up one AI question, or say why this user has none left."""
        with self.exclusive():
            self._change("ai_expired", _now(-DAY))
            left, why = self.ai_left(user, limits)
            if not left:
                return why
            self._change("ai_used", user, _now())
        return None

    def give_back_ai(self, user: str) -> None:
        """Undo the last take_ai, for a question the AI never answered."""
        with self.exclusive():
            self._change("ai_given_back", user)


def _now(shift: timedelta = timedelta()) -> str:
    return (datetime.now(timezone.utc) + shift).isoformat(timespec="seconds")


def _pack(cohort: frozenset) -> bytes:
    return b"".join(bytes.fromhex(h) for h in sorted(cohort))


def _unpack(blob: bytes) -> frozenset:
    return frozenset(blob[i:i + HASH_BYTES].hex() for i in range(0, len(blob), HASH_BYTES))
