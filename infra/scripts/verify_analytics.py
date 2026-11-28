"""End-to-end analytics check against the running compose stack (`make up-app` and `make seed`).

Asks ai-api one streamed question with a fresh request id, then asserts that:
  1. Langfuse has the answer's trace (found by request id) with its retrieval span and generation,
  2. Prometheus, through Grafana, has the ai-api answer metrics,
  3. Grafana's "docQA analytics" Postgres datasource can read the analytics views,
  4. the "docQA · Answering" dashboard is provisioned.

Stdlib only. Usage:  uv run python -I infra/scripts/verify_analytics.py
Exit code 0 on success, 1 on failure.
"""

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

# The dev corpus ids (services/ai-api/src/docqa_ai_api/dev_corpus.py), derived the same way.
DEV_NAMESPACE = uuid.UUID("4b0c2a0e-6c1a-5f8e-8d3b-2f6a1e9c7d40")
TENANT = "tenant_demo"
QUESTION = "How many days of annual leave do employees get?"
DASHBOARD_UID = "docqa-answering"
HTTP_OK = 200

type Check = Callable[[], tuple[bool, str]]


def _say(message: str, *, error: bool = False) -> None:
    (sys.stderr if error else sys.stdout).write(message + "\n")


def _request(
    url: str, *, data: Any = None, headers: dict[str, str] | None = None
) -> tuple[int, Any]:
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(  # noqa: S310 - fixed local URLs
        url, data=body, headers={"Content-Type": "application/json", **(headers or {})}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as err:
        return err.code, None
    except urllib.error.URLError as err:
        return 0, str(err.reason)
    text = raw.decode()
    try:
        return status, json.loads(text) if text else None
    except ValueError:
        return status, text


def ask(ai_api: str, request_id: str) -> tuple[bool, str]:
    """Ask the dev corpus one streamed question as an engineer of the demo tenant."""
    headers = {
        "X-Request-ID": request_id,
        "X-Docqa-Tenant-Id": str(uuid.uuid5(DEV_NAMESPACE, f"tenant:{TENANT}")),
        "X-Docqa-User-Id": str(uuid.uuid5(DEV_NAMESPACE, f"user:{TENANT}:u_eng_1")),
        "X-Docqa-Group-Ids": "",
    }
    status, body = _request(
        f"{ai_api}/v1/query/stream", data={"question": QUESTION}, headers=headers
    )
    if status != HTTP_OK or not isinstance(body, str) or "event: done" not in body:
        return False, f"ai-api stream -> HTTP {status}"
    return True, "ai-api streamed an answer"


def langfuse_check(langfuse: str, auth: str, request_id: str, since: datetime) -> Check:
    """Find the trace whose metadata carries ``request_id``; it needs both observations."""
    headers = {"Authorization": f"Basic {auth}"}

    def check() -> tuple[bool, str]:
        params = urllib.parse.urlencode(
            {"name": "answer", "fromTimestamp": since.isoformat(), "limit": "50"}
        )
        status, body = _request(f"{langfuse}/api/public/traces?{params}", headers=headers)
        if status != HTTP_OK or not isinstance(body, dict):
            return False, f"Langfuse traces -> HTTP {status}"
        ours = [
            t
            for t in body.get("data", [])
            if (t.get("metadata") or {}).get("request_id") == request_id
        ]
        if not ours:
            return False, "no Langfuse trace for the request yet"
        trace_id = ours[0]["id"]
        status, trace = _request(f"{langfuse}/api/public/traces/{trace_id}", headers=headers)
        names = sorted(o.get("name") for o in (trace or {}).get("observations", []))
        if names != ["llm.generate", "retrieval"]:
            return False, f"Langfuse trace {trace_id} has observations {names}"
        return True, f"Langfuse trace {trace_id} with retrieval and llm.generate"

    return check


def prometheus_check(grafana: str) -> Check:
    """The ai-api answer histogram has samples."""

    def check() -> tuple[bool, str]:
        query = 'sum(docqa_answer_duration_seconds_count{service_name="docqa-ai-api"})'
        params = urllib.parse.urlencode({"query": query})
        status, body = _request(
            f"{grafana}/api/datasources/proxy/uid/prometheus/api/v1/query?{params}"
        )
        result = (body or {}).get("data", {}).get("result", []) if isinstance(body, dict) else []
        if status != HTTP_OK or not result or float(result[0]["value"][1]) < 1:
            return False, "no docqa_answer_duration_seconds samples in Prometheus yet"
        return True, f"Prometheus has {result[0]['value'][1]} answers"

    return check


def postgres_check(grafana: str) -> Check:
    """Grafana's analytics datasource reads the views (the seed creates document versions)."""

    def check() -> tuple[bool, str]:
        payload = {
            "from": "now-1h",
            "to": "now",
            "queries": [
                {
                    "refId": "A",
                    "datasource": {"uid": "docqa-analytics"},
                    "rawSql": "SELECT count(*) AS n FROM analytics.document_versions",
                    "format": "table",
                }
            ],
        }
        status, body = _request(f"{grafana}/api/ds/query", data=payload)
        try:
            frame = body["results"]["A"]["frames"][0]
            count = frame["data"]["values"][0][0]
        except (KeyError, IndexError, TypeError):
            return False, f"analytics datasource query -> HTTP {status}"
        if count < 1:
            return False, "analytics.document_versions is empty: run `make seed`"
        return True, f"Grafana reads analytics views ({count} document versions)"

    return check


def dashboard_check(grafana: str) -> Check:
    """The docQA dashboard is provisioned."""

    def check() -> tuple[bool, str]:
        status, _ = _request(f"{grafana}/api/dashboards/uid/{DASHBOARD_UID}")
        if status != HTTP_OK:
            return False, f"dashboard {DASHBOARD_UID} -> HTTP {status}"
        return True, f"dashboard {DASHBOARD_UID} is provisioned"

    return check


def wait_for(check: Check, deadline: float) -> tuple[bool, str]:
    """Retry ``check`` until it passes or ``deadline`` (monotonic seconds) passes."""
    ok, reason = check()
    while not ok and time.monotonic() < deadline:
        time.sleep(3)
        ok, reason = check()
    return ok, reason


def main() -> int:
    """Ask once, then wait for every signal to show up."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ai-api", default="http://localhost:8001")
    parser.add_argument("--grafana", default="http://localhost:3002")
    parser.add_argument("--langfuse", default="http://localhost:3001")
    parser.add_argument("--langfuse-public-key", default="pk-lf-docqa-local")
    parser.add_argument("--langfuse-secret-key", default="sk-lf-docqa-local")
    parser.add_argument("--timeout", type=float, default=90.0, help="seconds to wait")
    args = parser.parse_args()

    request_id = f"analytics-check-{uuid.uuid4()}"
    since = datetime.now(UTC) - timedelta(minutes=1)
    ok, reason = ask(args.ai_api, request_id)
    _say(("OK: " if ok else "FAIL: ") + reason, error=not ok)
    if not ok:
        return 1
    auth = base64.b64encode(
        f"{args.langfuse_public_key}:{args.langfuse_secret_key}".encode()
    ).decode()
    checks = [
        langfuse_check(args.langfuse, auth, request_id, since),
        prometheus_check(args.grafana),
        postgres_check(args.grafana),
        dashboard_check(args.grafana),
    ]
    deadline = time.monotonic() + args.timeout
    failed = 0
    for check in checks:
        ok, reason = wait_for(check, deadline)
        _say(("OK: " if ok else "FAIL: ") + reason, error=not ok)
        failed += not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
