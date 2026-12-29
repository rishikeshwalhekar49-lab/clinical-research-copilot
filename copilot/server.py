"""Start the website: python -m copilot.server

Settings come from the environment or a local .env file; see .env.example.
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

import uvicorn

from .api import create_app
from .flow import Copilot
from .guard import GuardedQueryService
from .limits import Limits
from .llm import LLM, load_env

ROOT = Path(__file__).resolve().parent.parent


def session_secret(on_render: bool) -> bytes:
    if secret := os.environ.get("SESSION_SECRET", "").strip():
        return secret.encode()
    if on_render:       # a secret kept on Render's disk would be lost at every restart, and every user with it
        sys.exit("SESSION_SECRET is not set")
    path = ROOT / ".secrets" / "session.key"
    if not path.exists():
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip().encode()


def main() -> None:
    load_env(ROOT / ".env")
    on_render = "RENDER" in os.environ
    store = Path(os.environ.get("STORE_DB") or ROOT / "output" / "serving.db")
    if not store.is_file():
        sys.exit(f"{store} does not exist. Build it with: python -m copilot.serving")
    service = GuardedQueryService(store, os.environ.get("GUARD_DB") or ROOT / "output" / "guard.db",
                                  limits=Limits.from_env())
    app = create_app(Copilot(service, LLM.from_env()), session_secret(on_render), ROOT / "web" / "dist", https=on_render)
    # One worker: questions waiting for confirmation are kept in memory. Render sets WEB_CONCURRENCY, so say it here.
    uvicorn.run(app, host="0.0.0.0" if on_render else "127.0.0.1", workers=1, access_log=False,
                port=int(os.environ.get("PORT") or (10000 if on_render else 8000)))


if __name__ == "__main__":
    main()
