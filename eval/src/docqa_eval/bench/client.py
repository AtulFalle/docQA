"""Drives the backend the way the web app does: presigned multipart upload, then job polling.

Black box on purpose: only the public HTTP API, as a seeded dev user (``AUTH_MODE=dev``) or
with a bearer token (``AUTH_MODE=oidc``).
"""

import hashlib
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

import httpx

DEV_USER_HEADER = "X-Docqa-Dev-User"
JOB_DONE = frozenset({"succeeded", "failed", "cancelled"})
# Docker Desktop's port forwarding occasionally resets a connection under parallel load.
RETRIES = 4


def _retrying(call: Callable[[], httpx.Response]) -> httpx.Response:
    """Run an idempotent request, retrying network errors (not HTTP errors) with backoff."""
    for attempt in range(RETRIES):
        try:
            return call()
        except httpx.TransportError:
            if attempt == RETRIES - 1:
                raise
            time.sleep(0.5 * 2**attempt)
    raise AssertionError("unreachable")  # pragma: no cover


class BenchError(RuntimeError):
    """A benchmark step failed in a way the run cannot continue from."""


@dataclass(frozen=True)
class Upload:
    """A finished upload: the document and the ingest job it started."""

    document_id: str
    job_id: str


@dataclass(frozen=True)
class Answer:
    """One question as the bench saw it: HTTP status, and seconds to first event and to the end."""

    status: int
    first_event_s: float | None
    total_s: float
    done: bool
    started_at: float
    cited: tuple[str, ...] = ()
    """Ids of the documents the final answer cites."""


@dataclass(frozen=True)
class JobOutcome:
    """How an ingest job ended, and when the bench saw it end."""

    status: str
    error_code: str | None
    finished_monotonic: float


class BackendClient:
    """A thin client for the parts of the backend API the bench uses."""

    def __init__(
        self,
        base_url: str,
        *,
        dev_user: str | None = None,
        token: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Talk to ``base_url`` (for example http://localhost:3000) as one user."""
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif dev_user:
            headers[DEV_USER_HEADER] = dev_user
        self._api = httpx.Client(
            base_url=f"{base_url}/api/v1", headers=headers, timeout=120, transport=transport
        )
        # Part URLs are presigned for the web origin; they carry their own auth.
        self._storage = httpx.Client(timeout=300, transport=transport)

    def close(self) -> None:
        """Close both HTTP clients."""
        self._api.close()
        self._storage.close()

    def upload(
        self, filename: str, content: bytes, *, mime: str, visibility: str = "tenant"
    ) -> Upload:
        """Upload ``content`` through presigned multipart parts and complete it."""
        plan = self._json(
            self._api.post(
                "/uploads",
                json={
                    "filename": filename,
                    "sizeBytes": len(content),
                    "mimeType": mime,
                    "sha256": hashlib.sha256(content).hexdigest(),
                },
            ),
            201,
        )
        size = int(plan["partSizeBytes"])
        for part in plan["partUrls"]:
            start = (int(part["partNumber"]) - 1) * size
            chunk = content[start : start + size]
            url = part["url"]
            response = _retrying(partial(self._storage.put, url, content=chunk))
            if response.status_code != 200:  # noqa: PLR2004 - HTTP OK
                raise BenchError(f"part {part['partNumber']} of {filename}: {response.status_code}")
        done = self._json(
            self._api.post(
                f"/uploads/{plan['uploadId']}/complete", json={"visibility": visibility}
            ),
            202,
        )
        return Upload(document_id=done["documentId"], job_id=done["jobId"])

    def wait_for_job(self, job_id: str, *, timeout_s: float, poll_s: float = 0.5) -> JobOutcome:
        """Poll the job until it ends; raise if it does not end within ``timeout_s``."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            job = self._json(_retrying(lambda: self._api.get(f"/jobs/{job_id}")), 200)
            if job.get("status") in JOB_DONE:
                return JobOutcome(job["status"], job.get("errorCode"), time.monotonic())
            time.sleep(poll_s)
        raise BenchError(f"job {job_id} did not finish within {timeout_s:.0f} s")

    def delete(self, document_id: str) -> None:
        """Delete a document (hidden at once, its vectors removed by a job)."""
        response = _retrying(lambda: self._api.delete(f"/documents/{document_id}"))
        if response.status_code != 204:  # noqa: PLR2004 - HTTP No Content
            raise BenchError(f"DELETE /documents/{document_id}: {response.status_code}")

    def ask(self, question: str) -> Answer:
        """Ask through the streamed ``QUERY /queries``, as the web app does, and time it."""
        started_at = time.time()
        started = time.perf_counter()
        first: float | None = None
        done = False
        cited: tuple[str, ...] = ()
        headers = {"Accept": "text/event-stream", "Idempotency-Key": f"bench-{uuid.uuid4().hex}"}
        try:
            with self._api.stream(
                "QUERY", "/queries", json={"question": question}, headers=headers
            ) as response:
                for line in response.iter_lines():
                    if line.startswith("event:"):
                        first = first if first is not None else time.perf_counter() - started
                        done = done or line == "event: done"
                    elif done and line.startswith("data:"):
                        cited = _cited(line.removeprefix("data:"))
                status = response.status_code
        except httpx.HTTPError:
            status = 0
        return Answer(status, first, time.perf_counter() - started, done, started_at, cited)

    @staticmethod
    def _json(response: httpx.Response, expected: int) -> dict[str, Any]:
        if response.status_code != expected:
            raise BenchError(
                f"{response.request.method} {response.request.url.path}: "
                f"{response.status_code} {response.text[:300]}"
            )
        body: dict[str, Any] = response.json()
        return body


def _cited(data: str) -> tuple[str, ...]:
    citations = json.loads(data).get("citations", [])
    return tuple(c["documentId"] for c in citations)
