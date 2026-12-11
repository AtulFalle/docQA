"""Smoke check of the vLLM model servers (`make up-vllm`, or the compose profiles by hand).

Talks to each server the way docQA's providers do and asserts that:
  1. every server is healthy and serves exactly one model (what `model: auto` needs),
  2. the LLM answers a chat completion and a stream, with and without a per-tenant cache_salt,
  3. the embedder returns 768-dimension vectors and accepts an ingest priority,
  4. the reranker puts the relevant passage first,
  5. eight questions at once all succeed (batching works; not a benchmark),
  6. each server's /metrics has the vllm: series the Grafana row and alerts read.

Servers you did not start are skipped with --skip-embed / --skip-rerank.
Stdlib only. Usage:  uv run python -I infra/scripts/verify_vllm.py [--wait 900]
Exit code 0 on success, 1 on failure.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

HTTP_OK = 200
EMBED_DIMENSION = 768
PARALLEL_QUESTIONS = 8
LEAVE = "Employees get 18 days of annual leave per year."
PASSAGES = ["Parking is free for staff.", LEAVE, "The notice period is 30 days."]

type Check = Callable[[], tuple[bool, str]]


def _say(message: str, *, error: bool = False) -> None:
    (sys.stderr if error else sys.stdout).write(message + "\n")


class Server:
    """One vLLM server: its OpenAI base URL (ending in /v1) and API key."""

    def __init__(self, base_url: str, api_key: str, *, timeout: float = 300.0) -> None:
        """Talk to ``base_url`` with ``api_key``; a request gives up after ``timeout`` seconds."""
        self._timeout = timeout
        self.base_url = base_url.rstrip("/")
        self.root = self.base_url.removesuffix("/v1")
        self._api_key = api_key

    def call(self, path: str, data: Any = None, *, root: bool = False) -> tuple[int, Any]:
        """GET (no data) or POST JSON; returns (status, parsed JSON or text). 0 means no answer."""
        url = (self.root if root else self.base_url) + path
        req = urllib.request.Request(  # noqa: S310 - local URLs given on the command line
            url,
            data=json.dumps(data).encode() if data is not None else None,
            method="POST" if data is not None else "GET",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:  # noqa: S310
                status, text = resp.status, resp.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode(errors="replace")[:300]
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            return 0, str(err)
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, text

    def model(self) -> str:
        """The one model the server serves, or '' if it serves none or several."""
        status, body = self.call("/models")
        ids = [m["id"] for m in body.get("data", [])] if status == HTTP_OK else []
        return ids[0] if len(ids) == 1 else ""


def wait_healthy(server: Server, seconds: float) -> tuple[bool, str]:
    """Poll /health until it answers 200; the first start downloads the model."""
    deadline = time.monotonic() + seconds
    while True:
        status, body = server.call("/health", root=True)
        if status == HTTP_OK:
            model = server.model()
            return bool(model), f"healthy, serves {model or 'no single model'}"
        if time.monotonic() > deadline:
            return False, f"not healthy after {seconds:.0f}s: {status} {body}"
        time.sleep(10)


def chat(server: Server, model: str, *, salt: str = "", stream: bool = False) -> tuple[bool, str]:
    """One short chat completion; ``salt`` is sent as cache_salt like the vllm provider does."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Answer in one short sentence using only the source."},
            {"role": "user", "content": f"Source: {LEAVE}\nQuestion: How many leave days?"},
        ],
        "max_tokens": 32,
        "temperature": 0,
        "stream": stream,
    }
    if salt:
        payload["cache_salt"] = salt
    status, body = server.call("/chat/completions", payload)
    if status != HTTP_OK:
        return False, f"{status} {body}"
    if stream:
        ok = isinstance(body, str) and "data: [DONE]" in body
        return ok, "stream ended with [DONE]" if ok else "stream did not end"
    text = body["choices"][0]["message"]["content"].strip()
    return bool(text), repr(text[:80])


def llm_checks(server: Server, model: str) -> list[tuple[str, Check]]:
    """Chat, salted chat for two tenants, streaming, and eight questions at once."""

    def parallel() -> tuple[bool, str]:
        started = time.monotonic()
        with ThreadPoolExecutor(PARALLEL_QUESTIONS) as pool:
            results = list(
                pool.map(lambda i: chat(server, model, salt=f"t{i}"), range(PARALLEL_QUESTIONS))
            )
        failed = [msg for ok, msg in results if not ok]
        took = time.monotonic() - started
        return not failed, f"{PARALLEL_QUESTIONS} at once in {took:.1f}s" + (
            f"; failed: {failed[0]}" if failed else ""
        )

    return [
        ("llm chat", lambda: chat(server, model)),
        ("llm chat, tenant A salt", lambda: chat(server, model, salt="tenant-a")),
        ("llm chat, tenant B salt", lambda: chat(server, model, salt="tenant-b")),
        ("llm stream", lambda: chat(server, model, stream=True)),
        ("llm batching", parallel),
    ]


def embed_check(server: Server, model: str) -> Check:
    """Embed two passages at ingest priority and one question; check the dimension."""

    def check() -> tuple[bool, str]:
        docs = [f"search_document: {p}" for p in PASSAGES[:2]]
        status, body = server.call("/embeddings", {"model": model, "input": docs, "priority": 10})
        if status != HTTP_OK:
            return False, f"ingest batch: {status} {body}"
        status, query = server.call(
            "/embeddings", {"model": model, "input": ["search_query: leave days"]}
        )
        if status != HTTP_OK:
            return False, f"query: {status} {query}"
        sizes = {len(item["embedding"]) for item in body["data"] + query["data"]}
        return sizes == {EMBED_DIMENSION}, f"dimensions {sorted(sizes)}, priority accepted"

    return check


def rerank_check(server: Server, model: str) -> Check:
    """Rerank three passages for a leave question; the leave passage must come first."""

    def check() -> tuple[bool, str]:
        status, body = server.call(
            "/rerank",
            {
                "model": model,
                "query": "How many days of annual leave do employees get?",
                "documents": PASSAGES,
                "top_n": 3,
                "return_documents": False,
            },
        )
        if status != HTTP_OK:
            return False, f"{status} {body}"
        ranked = sorted(body["results"], key=lambda r: -r["relevance_score"])
        best = ranked[0]
        ok = PASSAGES[best["index"]] == LEAVE
        return ok, f"best passage {best['index']} at {best['relevance_score']:.3f}"

    return check


def metrics_check(server: Server, series: str) -> Check:
    """The server's /metrics exposes ``series`` (what Prometheus scrapes)."""

    def check() -> tuple[bool, str]:
        status, body = server.call("/metrics", root=True)
        ok = status == HTTP_OK and isinstance(body, str) and series in body
        return ok, f"{series} present" if ok else f"{series} missing ({status})"

    return check


def run(checks: list[tuple[str, Check]]) -> bool:
    """Run checks in order, print PASS/FAIL lines, and return whether all passed."""
    passed = True
    for name, check in checks:
        ok, detail = check()
        passed &= ok
        _say(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}", error=not ok)
    return passed


def server_checks(name: str, server: Server, wait: float) -> list[tuple[str, Check]]:
    """Health first; the model-specific checks only if the server came up."""
    ok, detail = wait_healthy(server, wait)
    _say(f"{'PASS' if ok else 'FAIL'}  {name} health: {detail}", error=not ok)
    if not ok:
        return [(f"{name} skipped", lambda: (False, "server not healthy"))]
    model = server.model()
    specific: list[tuple[str, Check]] = {
        "llm": lambda: llm_checks(server, model),
        "embed": lambda: [("embed vectors", embed_check(server, model))],
        "rerank": lambda: [("rerank order", rerank_check(server, model))],
    }[name]()
    series = "vllm:num_requests_running"
    return [*specific, (f"{name} metrics", metrics_check(server, series))]


def main() -> int:
    """Check the servers named on the command line; exit 1 if any check fails."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--llm", default="http://localhost:8010/v1")
    parser.add_argument("--embed", default="http://localhost:8011/v1")
    parser.add_argument("--rerank", default="http://localhost:8012/v1")
    parser.add_argument("--api-key", default="docqa-local-vllm")
    parser.add_argument("--wait", type=float, default=900.0, help="seconds to wait for health")
    parser.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="seconds per request; the first one compiles GPU kernels and can be slow",
    )
    parser.add_argument("--skip-llm", action="store_true")
    parser.add_argument("--skip-embed", action="store_true")
    parser.add_argument("--skip-rerank", action="store_true")
    args = parser.parse_args()

    wanted = [
        (name, url)
        for name, url, skip in (
            ("llm", args.llm, args.skip_llm),
            ("embed", args.embed, args.skip_embed),
            ("rerank", args.rerank, args.skip_rerank),
        )
        if not skip
    ]
    passed = True
    for name, url in wanted:
        server = Server(url, args.api_key, timeout=args.timeout)
        passed &= run(server_checks(name, server, args.wait))
    _say("all vLLM checks passed" if passed else "some vLLM checks failed", error=not passed)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
