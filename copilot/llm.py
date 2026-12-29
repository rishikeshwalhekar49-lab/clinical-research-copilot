"""One JSON answer from a language model, checked, with retries and a fallback model.

The model never gets tools: it returns JSON that must match a Pydantic schema and then pass the
caller's own check. Outages move on to the next model; a wrong answer gets one chance to be corrected.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TypeVar

import openai
from pydantic import BaseModel, ValidationError

CALL_TIMEOUT = 10       # seconds for one request; answers normally take about one
TOTAL_TIMEOUT = 25      # seconds for one agent, with every retry
REST = 30               # seconds an agent is not asked again after every model failed, so nobody waits for nothing
NEVER_RESTS = {"guardian"}      # skipping it would skip a safeguard, and it has its own short time limit
MAX_WAIT = 8            # if a model asks us to wait longer, use the next model instead
TRIES_PER_MODEL = 2
MAX_TOKENS = 2000       # includes hidden reasoning

BASE_URL = "https://api.groq.com/openai/v1"
# First choice, then fallback. Each agent has its own first choice because limits are per model.
MODELS = {
    "planner": "openai/gpt-oss-20b,openai/gpt-oss-120b",
    "query": "openai/gpt-oss-120b,qwen/qwen3.8-27b",
    "guardian": "qwen/qwen3.8-27b,openai/gpt-oss-120b",
}
BUSY = "the AI service is busy or not responding"
T = TypeVar("T", bound=BaseModel)


class LLMUnavailable(Exception):
    """No model could answer now. The message is safe to show."""


class LLMBadAnswer(Exception):
    """A model answered twice with something we could not use."""


class LLM:
    def __init__(self, client: openai.OpenAI | None, models: Mapping[str, list[str]], sleep=time.sleep,
                 clock=time.monotonic):
        self.client, self.models, self._sleep, self._clock = client, models, sleep, clock
        self._rests_until: dict[str, float] = {}

    @classmethod
    def from_env(cls) -> LLM:
        key = os.environ.get("GROQ_API_KEY", "").strip()
        client = openai.OpenAI(api_key=key, base_url=os.environ.get("LLM_BASE_URL") or BASE_URL, max_retries=0) \
            if key else None
        return cls(client, {agent: [m.strip() for m in (os.environ.get(f"LLM_MODEL_{agent.upper()}") or default)
                                    .split(",") if m.strip()] for agent, default in MODELS.items()})

    def ask(self, agent: str, instructions: str, data: dict, schema: type[T],
            check: Callable[[T], None] = lambda answer: None, record: Callable[[dict], None] = lambda event: None,
            within: float = TOTAL_TIMEOUT) -> T:
        """`data` goes in as JSON, apart from the instructions. `check` raises ValueError to reject an answer.
        `record` gets an event when an attempt starts ("started") and one when it ends, for the trace.
        `within` limits the seconds for all attempts together."""
        if self.client is None:
            raise LLMUnavailable("no AI key is configured")
        if self._clock() < self._rests_until.get(agent, 0):
            record({"agent": agent, "model": self.models[agent][0], "input": data, "outcome": "skipped", "ms": 0})
            raise LLMUnavailable(BUSY)
        first = [{"role": "system", "content": instructions},
                 {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]
        messages, models = first, list(self.models[agent])
        deadline, tries, mistakes = self._clock() + within, 0, 0
        while models and (left := deadline - self._clock()) > 1:
            started, text = self._clock(), ""
            record({"agent": agent, "model": models[0], "outcome": "started"})
            event = {"agent": agent, "model": models[0], "input": data, "outcome": "ok"}
            wait = None
            try:
                text = self._call(models[0], messages, schema, min(left, CALL_TIMEOUT, within * 0.6), event)
                answer = schema.model_validate_json(text)
                check(answer)
                event["output"] = answer.model_dump(exclude_none=True)
                return answer
            except (ValueError, openai.APIError) as error:
                if isinstance(error, openai.AuthenticationError):
                    event["outcome"] = "key_rejected"
                    raise LLMUnavailable("the AI key was rejected") from None
                if _is_wrong_answer(error):
                    event |= {"outcome": "wrong_answer", "problem": _explain(error)}
                    text = text or _rejected(error)
                    mistakes += 1
                    if mistakes > 1:
                        raise LLMBadAnswer(event["problem"]) from None
                    messages = [*first, {"role": "assistant", "content": text or "(no usable JSON)"},
                                {"role": "user", "content": f"Not accepted: {event['problem']}. Send corrected JSON."}]
                    continue
                event["outcome"] = _name(error)
                tries += 1
                wait = _wait(error, tries)
                if wait is None or wait > left or tries >= TRIES_PER_MODEL:
                    models.pop(0)
                    tries, wait = 0, None
            finally:
                event["ms"] = round((self._clock() - started) * 1000)
                if wait:
                    event["retry_in"] = round(wait, 1)
                record(event)
            if wait:
                self._sleep(wait)
        if agent not in NEVER_RESTS:
            self._rests_until[agent] = self._clock() + REST
        raise LLMUnavailable(BUSY)

    def _call(self, model: str, messages: list[dict], schema: type[BaseModel], timeout: float, event: dict) -> str:
        # Groq: gpt-oss takes include_reasoning, Qwen can switch reasoning off.
        reasoning = {"reasoning_effort": "none"} if model.startswith("qwen/") else \
            {"reasoning_effort": "low", "extra_body": {"include_reasoning": False}}
        response = self.client.chat.completions.create(
            model=model, messages=messages, temperature=0, max_completion_tokens=MAX_TOKENS, timeout=timeout,
            response_format={"type": "json_schema", "json_schema": {"name": schema.__name__, "strict": True,
                                                                    "schema": strict_schema(schema)}}, **reasoning)
        if response.usage:
            event |= {"tokens_in": response.usage.prompt_tokens, "tokens_out": response.usage.completion_tokens}
        if not response.choices or response.choices[0].finish_reason == "length":
            raise ValueError("the answer was cut off")
        return response.choices[0].message.content or ""


def _is_wrong_answer(error: Exception) -> bool:
    """Groq also reports JSON that misses the schema as a 400."""
    return isinstance(error, ValueError) or (isinstance(error, openai.BadRequestError) and "json" in str(error).lower())


def _explain(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'answer'}: {e['msg']}" for e in error.errors()[:5])
    if isinstance(error, openai.APIError):      # Groq names the exact field at the end of its message
        _, found, detail = str(_body(error).get("message", "")).partition("Error: ")
        return f"the JSON did not match the schema{': ' * bool(found)}{detail[:500]}"
    return str(error)[:500]


def _rejected(error: Exception) -> str:
    """What the model had written when Groq itself rejected it."""
    return str(_body(error).get("failed_generation") or "")


def _body(error: Exception) -> dict:
    body = getattr(error, "body", None)
    return body if isinstance(body, dict) else {}


def _name(error: openai.APIError) -> str:
    if isinstance(error, openai.APITimeoutError):
        return "timeout"
    status = getattr(error, "status_code", None)
    return "rate_limited" if status == 429 else f"error_{status}" if status else "no_connection"


def _wait(error: openai.APIError, tries: int) -> float | None:
    """Seconds before trying the same model again, or None if that is pointless."""
    status = getattr(error, "status_code", None)
    if status is not None and status != 429 and status < 498:       # Groq uses 498 for "over capacity"
        return None
    try:
        wait = float(error.response.headers["retry-after"])
    except (AttributeError, KeyError, ValueError):
        wait = 0.5 * 2 ** tries
    return wait if wait <= MAX_WAIT else None


def strict_schema(model: type[BaseModel]) -> dict:
    """The model's JSON schema in Groq's strict form: every field required, nothing extra allowed.

    Limits such as maxLength are left out because Groq does not document them; Pydantic still checks them.
    """
    keep = {"type", "properties", "items", "enum", "anyOf", "$ref", "$defs", "description"}

    def convert(node: dict) -> dict:
        out = {k: v for k, v in node.items() if k in keep}
        if "const" in node:
            out["enum"] = [node["const"]]
        if "properties" in node:
            out["properties"] = {name: convert(sub) for name, sub in node["properties"].items()}
            out |= {"required": list(node["properties"]), "additionalProperties": False}
        if "$defs" in node:
            out["$defs"] = {name: convert(sub) for name, sub in node["$defs"].items()}
        if "items" in node:
            out["items"] = convert(node["items"])
        if "anyOf" in node:
            out["anyOf"] = [convert(sub) for sub in node["anyOf"]]
        return out

    return convert(model.model_json_schema())


def load_env(path: Path | str = ".env") -> None:
    """Read KEY=value lines into the environment, without overriding what is already set."""
    if Path(path).is_file():
        for line in Path(path).read_text().splitlines():
            name, sep, value = line.partition("=")
            if sep and not name.lstrip().startswith("#") and value.strip():
                os.environ.setdefault(name.strip(), value.strip().strip("\"'"))
