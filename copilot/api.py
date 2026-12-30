"""The web API. It only passes requests on: every decision is made in flow.py, guardian.py and guard.py.

/api/ask, /api/reply, /api/count and /api/attack answer with a stream of server-sent events: one {"event": step} for
each step of the trace as it happens, then one {"result": ...} or {"error": message}.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import queue
import secrets
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as WebError

from .examples import SAVED
from .flow import Busy, Copilot, NotWaiting, UserError
from .guard_state import HistoryDown
from .vocab import KINDS

COOKIE = "copilot_user"
COOKIE_DAYS = 365
CRASH = "Something went wrong on the server. Try again."
log = logging.getLogger("copilot")
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
}


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Question(_Body):
    chat: str = Field(pattern=r"^[\w-]{8,64}$")
    question: str


class Reply(_Body):
    chat: str = Field(pattern=r"^[\w-]{8,64}$")
    id: str
    run: bool = False
    cancel: bool = False
    codes: list[str] | None = None
    specs: list[dict] | None = None


class FormCount(_Body):
    spec: dict


class AttackStep(_Body):
    step: int       # nothing else: the groups are fixed on the server


class Users:
    """Anonymous users, recognised by a signed cookie. Nobody can pick or guess another user's ID.

    Honest limit: without sign-in, clearing cookies makes someone a new user.
    """

    def __init__(self, secret: bytes):
        if len(secret) < 32:
            raise ValueError("the session secret must have at least 32 characters")
        self._secret = secret

    def _sign(self, user: str) -> str:
        return hmac.new(self._secret, f"user:{user}".encode(), hashlib.sha256).hexdigest()

    def new_cookie(self) -> str:
        user = secrets.token_hex(16)
        return f"{user}.{self._sign(user)}"

    def read(self, cookie: str | None) -> str | None:
        user, _, signature = (cookie or "").partition(".")
        return user if hmac.compare_digest(signature.encode(), self._sign(user).encode()) else None


class SafeHeaders:
    """Adds the security headers. Plain ASGI, so streamed answers pass through untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.update(HEADERS)
                if scope["path"].startswith("/api/"):
                    headers["Cache-Control"] = "no-store, no-transform"
            await send(message)

        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)


def stream(work: Callable[[Callable[[dict], None]], dict]) -> StreamingResponse:
    """Run work(emit) in its own thread and send every step as it happens.

    The work runs to its end even if the visitor leaves, so the guard's history is never left half-written.
    """
    messages: queue.SimpleQueue = queue.SimpleQueue()

    def run() -> None:
        try:
            messages.put({"result": work(lambda event: messages.put({"event": event}))})
        except (UserError, HistoryDown) as error:
            if isinstance(error, HistoryDown):
                log.error("the history can't be reached: %s", error.__cause__)
            messages.put({"error": str(error), "raise": error})
        except Exception as error:       # the details go to the server log only
            log.exception("a request failed")
            messages.put({"error": CRASH, "raise": error})

    threading.Thread(target=run, daemon=True).start()
    first = messages.get()
    if "raise" in first:        # nothing was sent yet, so this can still be a normal error response
        raise first["raise"]

    def lines() -> Iterator[str]:
        message = first
        while True:
            message.pop("raise", None)
            yield f"data: {json.dumps(message, ensure_ascii=False)}\n\n"
            if "event" not in message:
                return
            message = messages.get()

    return StreamingResponse(lines(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


def create_app(copilot: Copilot, secret: bytes, page: Path | str | None = None, https: bool = False) -> FastAPI:
    app = FastAPI(title="Clinical Research Copilot", docs_url=None, redoc_url=None, openapi_url=None)
    users = Users(secret)

    def user_id(request: Request) -> str:
        # Only /api/start hands out a cookie. Without one there is no history to check, so nothing is answered.
        user = users.read(request.cookies.get(COOKIE))
        if user is None:
            raise HTTPException(401, "Allow cookies for this site, then reload the page.")
        return user

    app.add_middleware(SafeHeaders)

    @app.exception_handler(UserError)
    def user_error(_: Request, error: UserError) -> JSONResponse:
        return JSONResponse({"message": str(error)}, 410 if isinstance(error, NotWaiting) else 409 if isinstance(error, Busy) else 422)

    @app.exception_handler(HistoryDown)
    def history_down(_: Request, error: HistoryDown) -> JSONResponse:
        return JSONResponse({"message": str(error)}, 503)

    @app.exception_handler(WebError)
    def web_error(_: Request, error: WebError) -> JSONResponse:
        return JSONResponse({"message": str(error.detail)}, error.status_code)

    @app.exception_handler(RequestValidationError)
    def bad_request(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse({"message": "The request was not in the expected form."}, 422)

    @app.exception_handler(Exception)
    def crash(_: Request, __: Exception) -> JSONResponse:       # the details go to the server log only
        return JSONResponse({"message": CRASH}, 500)

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True}

    @app.get("/api/start")
    def start(request: Request, response: Response) -> dict:
        """What the page needs first: a user cookie, and the terms for the form."""
        if users.read(request.cookies.get(COOKIE)) is None:
            response.set_cookie(COOKIE, users.new_cookie(), max_age=COOKIE_DAYS * 86400, httponly=True,
                                samesite="lax", secure=https)
        return {"ai": copilot.llm.client is not None, "smallest_group": copilot.service.k,
                "patients": copilot.service.total, "examples": list(SAVED), "attack": copilot.attack_step(0),
                "terms": {kind: sorted(({"code": code, "label": copilot.vocabulary.shown(kind, code)}
                                        for code in copilot.vocabulary.terms(kind)), key=lambda t: t["label"].lower())
                          for kind in KINDS}}

    @app.get("/api/history")
    def history(user: str = Depends(user_id)) -> dict:
        return copilot.history(user)

    @app.post("/api/ask")
    def ask(body: Question, user: str = Depends(user_id)) -> StreamingResponse:
        return stream(lambda emit: copilot.ask(user, body.chat, body.question, emit))

    @app.post("/api/reply")
    def reply(body: Reply, user: str = Depends(user_id)) -> StreamingResponse:
        answer = body.model_dump(exclude_none=True, exclude={"chat", "id"})
        return stream(lambda emit: copilot.reply(user, body.chat, body.id, answer, emit))

    @app.post("/api/count")
    def count(body: FormCount, user: str = Depends(user_id)) -> StreamingResponse:
        return stream(lambda emit: copilot.count(user, body.spec, emit))

    @app.post("/api/attack")
    def attack(body: AttackStep, user: str = Depends(user_id)) -> StreamingResponse:
        return stream(lambda emit: copilot.attack(user, body.step, emit))

    if page and Path(page).is_dir():
        app.mount("/", StaticFiles(directory=page, html=True))
    return app
