"""A fake Groq server behind the real openai client, so errors reach our code exactly as they would live."""
import json

import httpx2
import openai

from copilot.llm import LLM

PLANNER, QUERY, GUARDIAN, FALLBACK = "small", "big", "guard", "spare"


def error(status, message="error", **headers):
    return httpx2.Response(status, headers={k.replace("_", "-"): v for k, v in headers.items()},
                           json={"error": {"message": message, "type": "invalid_request_error"}})


def says(content, finish="stop"):
    """A normal reply; `content` is a dict (sent as JSON) or raw text."""
    text = content if isinstance(content, str) else json.dumps(content)
    return httpx2.Response(200, json={
        "id": "x", "object": "chat.completion", "created": 0, "model": "fake",
        "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}})


class FakeGroq:
    """Replies are given per model, in order. `requests` keeps every body that was sent."""

    def __init__(self, **replies):
        self.replies = {model: list(items) for model, items in replies.items()}
        self.requests, self.slept, self.now = [], [], 0.0
        client = openai.OpenAI(api_key="fake", base_url="http://groq.test/v1", max_retries=0,
                               http_client=httpx2.Client(transport=httpx2.MockTransport(self._handle)))
        self.llm = LLM(client, {"planner": [PLANNER, FALLBACK], "query": [QUERY, FALLBACK],
                                "guardian": [GUARDIAN, FALLBACK]},
                       sleep=self._sleep, clock=lambda: self.now)

    def _sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def _handle(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        queue = self.replies.get(body["model"])
        if body["model"] == GUARDIAN and queue is None:
            groups = json.loads(body["messages"][1]["content"])["groups"]
            return says({"verdicts": [{"why": "research", "concern": "none"}] * len(groups)})
        if not queue:
            raise AssertionError(f"unexpected call to {body['model']}")
        reply = queue.pop(0)
        if isinstance(reply, tuple):        # (seconds it takes, reply)
            self.now += reply[0]
            reply = reply[1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def data(self, model):
        """What each request to this model sent as its data."""
        return [json.loads(body["messages"][1]["content"]) for body in self.requests if body["model"] == model]
