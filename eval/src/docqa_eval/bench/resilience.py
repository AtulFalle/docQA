"""G1.5 and G1.6 (Discussion #179): a crashed worker resumes, an interrupted upload resumes.

``crash-recovery``: ingests a ``pages``-page PDF, restarts the worker container once the job is
about a third done, and waits for the job. The worker logs every indexed batch
(``ingest.batch_indexed``), so the pages indexed again after the restart are counted from its
logs. Records G1.5a the job still succeeds, and G1.5b pages redone ≤ one batch (50).

``big-upload``: uploads a ``size_mib`` file (1 GiB by default, the upload ceiling), stops
after half the parts as if the connection dropped, asks the backend what is left
(``GET /uploads/{id}``), sends only that, and completes. The bytes are generated part by part,
never held whole. Records G1.6a the upload completes after the interruption, and G1.6b parts
sent twice = 0. The document is deleted at once: G1.6 is about the upload, not its ingest.
"""

import hashlib
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from docqa_eval.bench.client import JOB_DONE, BackendClient, BenchError
from docqa_eval.bench.corpus import make_pdf, make_text
from docqa_eval.bench.results import GoalResult, ResultsStore

MIB = 1024**2
BATCH_PAGES = 50
# Either log format: JSON ("key": "value") or console (key=value).
_FIELD = r'"?{}"?\s*[=:]\s*"?([0-9a-f-]+)'
_DOCUMENT, _FIRST, _LAST = (
    re.compile(_FIELD.format(k)) for k in ("document_id", "first_page", "last_page")
)


@dataclass(frozen=True)
class CrashConfig:
    """Document size, which container to restart, and when."""

    pages: int = 1000
    worker_container: str = "docqa-worker-1"
    kill_at: float = 0.33
    timeout_s: float = 3600.0


@dataclass(frozen=True)
class UploadConfig:
    """How big the file is."""

    size_mib: int = 1024


def _docker(*args: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise BenchError(f"docker {args[0]} failed: {result.stderr.strip()[:300]}")
    return result.stdout + result.stderr


def redone_pages(logs: str, document_id: str, done_before: int) -> int:
    """Pages indexed again after the restart.

    These are the batches in ``logs`` ending at or before ``done_before``, the pages already
    finished when the worker was killed.
    """
    redone = 0
    for line in logs.splitlines():
        if "ingest.batch_indexed" not in line:
            continue
        document, first, last = (p.search(line) for p in (_DOCUMENT, _FIRST, _LAST))
        if not (document and first and last) or document.group(1) != document_id:
            continue
        if int(last.group(1)) <= done_before:
            redone += int(last.group(1)) - int(first.group(1)) + 1
    return redone


def crash_recovery(
    client: BackendClient, store: ResultsStore, run_id: str, config: CrashConfig
) -> list[GoalResult]:
    """Run G1.5; record and return the results."""
    content = make_pdf(config.pages, seed=5, tag=f"{run_id}-crash")
    upload = client.upload(f"bench-crash-{run_id[:8]}.pdf", content, mime="application/pdf")
    deadline = time.monotonic() + config.timeout_s
    done_before = 0
    while time.monotonic() < deadline:
        job = client.job(upload.job_id)
        done_before = int(job.get("progressCurrent") or 0)
        if done_before >= config.pages * config.kill_at or job.get("status") in JOB_DONE:
            break
        time.sleep(0.5)
    since = datetime.now(UTC).isoformat()
    _docker("restart", config.worker_container)
    outcome = client.wait_for_job(upload.job_id, timeout_s=config.timeout_s)
    logs = _docker("logs", "--since", since, config.worker_container)
    redone = redone_pages(logs, upload.document_id, done_before)
    client.delete(upload.document_id)
    details = {"pages": config.pages, "pages_done_at_kill": done_before, "status": outcome.status}
    results = [
        GoalResult(
            "G1.5a",
            "job succeeds after a worker crash",
            float(outcome.status == "succeeded"),
            "",
            "==",
            1,
            details,
        ),
        GoalResult(
            "G1.5b",
            "pages redone after the crash",
            float(redone),
            "pages",
            "<=",
            BATCH_PAGES,
            details,
        ),
    ]
    for result in results:
        store.record(run_id, result)
    return results


class _Virtual:
    """A ``size``-byte file that repeats one block, read part by part."""

    def __init__(self, block: bytes, size: int) -> None:
        self.block, self.size = block, size

    def read(self, start: int, end: int) -> bytes:
        end = min(end, self.size)
        offset = start % len(self.block)
        repeats = (end - start + offset) // len(self.block) + 1
        return (self.block * repeats)[offset : offset + end - start]

    def sha256(self) -> str:
        digest = hashlib.sha256()
        for start in range(0, self.size, 64 * MIB):
            digest.update(self.read(start, start + 64 * MIB))
        return digest.hexdigest()


def big_upload(
    client: BackendClient, store: ResultsStore, run_id: str, config: UploadConfig
) -> list[GoalResult]:
    """Run G1.6; record and return the results."""
    data = _Virtual(make_text(40, seed=3, tag=f"{run_id}-upload"), config.size_mib * MIB)
    started = time.monotonic()
    plan = client.start_upload(
        f"bench-upload-{run_id[:8]}.txt", data.size, mime="text/plain", sha256=data.sha256()
    )
    size = int(plan["partSizeBytes"])
    parts = plan["partUrls"]
    sent = [int(p["partNumber"]) for p in parts[: len(parts) // 2]]
    for part in parts[: len(parts) // 2]:
        number = int(part["partNumber"])
        client.put_part(part, data.read((number - 1) * size, number * size))
    resumed = client.resume_upload(plan["uploadId"])  # the "connection" is back
    again = [int(p["partNumber"]) for p in resumed["partUrls"] if int(p["partNumber"]) in sent]
    for part in resumed["partUrls"]:
        number = int(part["partNumber"])
        client.put_part(part, data.read((number - 1) * size, number * size))
    upload = client.complete(plan["uploadId"], visibility="private")
    seconds = time.monotonic() - started
    client.delete(upload.document_id)
    details = {
        "size_mib": config.size_mib,
        "parts": int(plan["partCount"]),
        "sent_before_interruption": len(sent),
        "stored_when_resumed": len(resumed["uploadedParts"]),
        "seconds": round(seconds, 1),
        "mib_per_s": round(config.size_mib / max(seconds, 1e-6), 1),
    }
    results = [
        GoalResult("G1.6a", "upload completes after an interruption", 1.0, "", "==", 1, details),
        GoalResult("G1.6b", "parts sent twice", float(len(again)), "parts", "==", 0, details),
    ]
    for result in results:
        store.record(run_id, result)
    return results
