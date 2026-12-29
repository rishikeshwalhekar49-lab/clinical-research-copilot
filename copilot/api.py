"""The web API. It only passes requests on: every decision is made in flow.py and guard.py."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as WebError

from .flow import Busy, Copilot, NotWaiting, UserError
from .vocab import KINDS

COOKIE = "copilot_user"
COOKIE_DAYS = 365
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


def create_app(copilot: Copilot, secret: bytes, page: Path | str | None = None, https: bool = False) -> FastAPI:
    app = FastAPI(title="Clinical Research Copilot", docs_url=None, redoc_url=None, openapi_url=None)
    users = Users(secret)

    def user_id(request: Request) -> str:
        # Only /api/start hands out a cookie. Without one there is no history to check, so nothing is answered.
        user = users.read(request.cookies.get(COOKIE))
        if user is None:
            raise HTTPException(401, "Allow cookies for this site, then reload the page.")
        return user

    @app.middleware("http")
    async def add_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(HEADERS)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(UserError)
    def user_error(_: Request, error: UserError) -> JSONResponse:
        return JSONResponse({"message": str(error)}, 409 if isinstance(error, (NotWaiting, Busy)) else 422)

    @app.exception_handler(WebError)
    def web_error(_: Request, error: WebError) -> JSONResponse:
        return JSONResponse({"message": str(error.detail)}, error.status_code)

    @app.exception_handler(RequestValidationError)
    def bad_request(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse({"message": "The request was not in the expected form."}, 422)

    @app.exception_handler(Exception)
    def crash(_: Request, __: Exception) -> JSONResponse:       # the details go to the server log only
        return JSONResponse({"message": "Something went wrong on the server. Try again."}, 500)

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
                "terms": {kind: sorted(({"code": code, "label": copilot.vocabulary.shown(kind, code)}
                                        for code in copilot.vocabulary.terms(kind)), key=lambda t: t["label"].lower())
                          for kind in KINDS}}

    # Plain functions, so a slow AI answer runs in a worker thread and does not hold up other users.
    @app.post("/api/ask")
    def ask(body: Question, user: str = Depends(user_id)) -> dict:
        return copilot.ask(user, body.chat, body.question)

    @app.post("/api/reply")
    def reply(body: Reply, user: str = Depends(user_id)) -> dict:
        return copilot.reply(user, body.chat, body.id, body.model_dump(exclude_none=True, exclude={"chat", "id"}))

    @app.post("/api/count")
    def count(body: FormCount, user: str = Depends(user_id)) -> dict:
        return copilot.count(user, body.spec)

    if page and Path(page).is_dir():
        app.mount("/", StaticFiles(directory=page, html=True))
    return app
