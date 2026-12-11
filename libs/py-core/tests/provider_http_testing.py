"""Test helpers for HTTP model-server providers: a recording mock transport."""

import json
from collections.abc import Callable

import httpx
import pytest

from docqa_core.providers import _http
from docqa_core.providers._http import HttpConnection, ProviderHttp


class Recorder:
    """Answers each request with the next response (the last one repeats) and records them."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


def mock_http(
    recorder: Callable[[httpx.Request], httpx.Response],
    *,
    label: str = "test",
    **connection: object,
) -> ProviderHttp:
    settings = HttpConnection.model_validate({"base_url": "http://models.test", **connection})
    return ProviderHttp(settings, label=label, transport=httpx.MockTransport(recorder))


def record_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the retry backoff sleep with a no-op that records how long it would wait."""
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(_http.asyncio, "sleep", fake_sleep)
    return slept
