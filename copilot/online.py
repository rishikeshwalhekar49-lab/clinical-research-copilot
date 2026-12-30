"""A Postgres database for a server whose own disk does not last, like Render's free plan.

It holds the patient store, which the server copies to its disk when it starts, and a log of every change to the
guard's history. A change is saved here before the visitor sees the answer. If that fails, there is no answer.

Upload the store from your own computer with: python -m copilot.online
"""
from __future__ import annotations

import getpass
import gzip
import io
import json
import shutil
import sqlite3
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

from .guard_state import HistoryDown, store_fingerprint

SCHEMA = """
CREATE TABLE IF NOT EXISTS store_parts (part INTEGER PRIMARY KEY, data BYTEA NOT NULL);
CREATE TABLE IF NOT EXISTS guard_log (
    id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    change  TEXT NOT NULL,
    fields  TEXT NOT NULL,      -- JSON, with null in the place of the cohort
    cohort  BYTEA
);
"""
SETTINGS = "-c lock_timeout=5s -c statement_timeout=30s -c idle_in_transaction_session_timeout=30s"
ONE_AT_A_TIME = 7_310_610       # any fixed number: whoever holds this lock is the only one changing the history
PART = 2**20


class OnlineError(RuntimeError):
    """Something to fix in the setup. The message holds no password."""


def connect(url: str) -> psycopg.Connection:
    try:
        parts = conninfo_to_dict(url)
    except psycopg.ProgrammingError:
        raise OnlineError("the database address is not valid") from None      # the original message may quote the password
    here = (parts.get("host") or "/").startswith("/") or parts["host"] in ("localhost", "127.0.0.1")
    encrypted = {} if here or "sslmode" in parts else {"sslmode": "require"}
    return psycopg.connect(url, connect_timeout=10, options=SETTINGS, keepalives_idle=30, tcp_user_timeout=10_000, **encrypted)


class GuardLog:
    """The guard's history outside this server. GuardState keeps the working copy and calls these three in turn."""

    def __init__(self, url: str):
        self._url, self._db = url, None
        with connect(url) as db:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ONE_AT_A_TIME,))
            db.execute(SCHEMA)

    def begin(self, seen: int) -> list[tuple[int, str, list]]:
        """Wait until no other server is changing the history, and return the changes after number `seen`.

        During an update Render runs the old and the new server side by side for a moment. Without this, a visitor
        could get one half of an attack from each.
        """
        for last_try in (False, True):      # a connection that was idle for long may be gone
            try:
                self._db = self._db or connect(self._url)
                self._db.execute("SELECT pg_advisory_xact_lock(%s)", (ONE_AT_A_TIME,))
                rows = self._db.execute("SELECT id, change, fields, cohort FROM guard_log WHERE id > %s ORDER BY id", (seen,))
                return [(number, change, [cohort if value is None else value for value in json.loads(fields)])
                        for number, change, fields, cohort in rows]
            except psycopg.Error as error:
                self.undo()
                if last_try:
                    raise HistoryDown() from error

    def save(self, changes: list[tuple[str, tuple]]) -> int | None:
        """Save the changes for good and let the next server in. Returns the number of the last one."""
        number = None
        try:
            for change, values in changes:
                fields = json.dumps([None if isinstance(value, bytes) else value for value in values])
                cohort = next((value for value in values if isinstance(value, bytes)), None)
                number = self._db.execute("INSERT INTO guard_log (change, fields, cohort) VALUES (%s, %s, %s) RETURNING id",
                                          (change, fields, cohort)).fetchone()[0]
            self._db.commit()
        except psycopg.Error as error:
            raise HistoryDown() from error
        return number

    def undo(self) -> None:
        """Forget what was not saved, and start the next change on a new connection."""
        if self._db is not None:
            self._db.close()
            self._db = None

    close = undo


def save_store(url: str, store: Path) -> int:
    """Replace the online patient store. Returns the size of what was sent."""
    if not store.is_file():
        raise OnlineError(f"{store} does not exist. Build it with: python -m copilot.serving")
    local = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    try:
        if not local.execute("SELECT 1 FROM sqlite_master WHERE name = 'vocabulary'").fetchone():
            raise OnlineError(f"{store} is not the small store made by python -m copilot.serving")
        fingerprint = store_fingerprint(local)
    finally:
        local.close()
    packed = gzip.compress(store.read_bytes(), 9)
    with connect(url) as db:        # all or nothing
        db.execute("SELECT pg_advisory_xact_lock(%s)", (ONE_AT_A_TIME,))
        db.execute(SCHEMA)
        used = db.execute("SELECT fields FROM guard_log WHERE change = 'store' ORDER BY id LIMIT 1").fetchone()
        if used and json.loads(used[0]) != [fingerprint]:
            raise OnlineError("the history online belongs to a different patient store (was the secret key changed?)")
        db.execute("DELETE FROM store_parts")
        for part, start in enumerate(range(0, len(packed), PART)):
            db.execute("INSERT INTO store_parts VALUES (%s, %s)", (part, packed[start:start + PART]))
    return len(packed)


def load_store(url: str, target: Path) -> Path:
    with connect(url) as db:
        db.execute(SCHEMA)
        parts = db.execute("SELECT data FROM store_parts ORDER BY part", binary=True).fetchall()
    if not parts:
        raise OnlineError("the database holds no patient store yet. Upload it with: python -m copilot.online")
    packed = io.BytesIO(b"".join(data for data, in parts))
    with gzip.open(packed) as whole, open(target, "wb") as file:       # piece by piece: the free plan has little memory
        shutil.copyfileobj(whole, file, PART)       # fails if anything is missing or changed
    return target


def wrong_address(url: str) -> str | None:
    """What is wrong with a pasted address, without repeating it."""
    if not url.startswith(("postgresql://", "postgres://")):
        return "that is not a database address. It starts with postgresql://"
    if url.count("://") > 1:        # Postgres would take the second copy for a name, and quote it with the password
        return "the address was pasted more than once"
    if "." not in url.rpartition("@")[2].partition("/")[0] and "@localhost" not in url:
        return "that is the Internal Database URL, which only works inside Render. Copy the External one"
    return None


def main() -> None:
    print("Uploads output/serving.db to the online database. Ctrl+C stops it.")
    while True:
        url = getpass.getpass("Paste the database's External Database URL (it stays hidden), then press Enter: ").strip()
        # Say so at once: a second paste would show up on the screen.
        print("Received. Do not paste it again. Uploading, this can take a minute...", flush=True)
        try:
            if problem := wrong_address(url):
                raise OnlineError(problem)
            size = save_store(url, Path(__file__).resolve().parent.parent / "output" / "serving.db")
        except (OnlineError, psycopg.Error) as error:
            password = url.rpartition("@")[0].rpartition(":")[2]
            reason = str(error).replace(password, "[hidden]") if password else str(error)
            print(f"Not uploaded: {reason}\nTry again.\n")
            continue
        print(f"Uploaded {size / 2**20:.0f} MB.")
        return


if __name__ == "__main__":
    main()
