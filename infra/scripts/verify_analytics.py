"""End-to-end check of the question path against the running stack (`make up-app` and `make seed`).

Asks one question the way the web app does, `QUERY /api/v1/queries` on the backend as the dev user
u_eng_1, rates the answer, then asserts that:
  1. the stream sent `query`, `delta` and `done`, with citations carrying document titles,
  2. the rating was stored,
  3. Langfuse has the answer's trace (its id is the query id) with retrieval, generation and the
     user_feedback score,
  4. Prometheus, through Grafana, has backend and ai-api answer metrics,
  5. Grafana's "docQA analytics" datasource sees the query, answered, with its latency,
  6. the "docQA · Answering" dashboard is provisioned.

Stdlib only. Usage:  uv run python -I infra/scripts/verify_analytics.py
Exit code 0 on success, 1 on failure.
"""

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

QUESTION = "How many days of annual leave do employees get?"
DEV_USER = "u_eng_1"
DASHBOARD_UID = "docqa-answering"
HTTP_OK = 200

type Check = Callable[[], tuple[bool, str]]


def _say(message: str, *, error: bool = False) -> None:
    (sys.stderr if error else sys.stdout).write(message + "\n")


def _request(
    url: str,
    *,
    method: str = "GET",
    data: Any = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(  # noqa: S310 - fixed local URLs
        url,
        data=body,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode(errors="replace")
    except urllib.error.URLError as err:
        return 0, str(err.reason)
    text = raw.decode()
    try:
        return status, json.loads(text) if text else None
    except ValueError:
        return status, text


def sse_events(text: str) -> list[tuple[str, Any]]:
    """Parse a text/event-stream body into (event, data) pairs; comments are skipped."""
    events = []
    for block in text.replace("\r\n", "\n").strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields and "data" in fields:
            events.append((fields["event"], json.loads(fields["data"])))
    return events


def ask(backend: str, request_id: str) -> tuple[dict[str, Any] | None, str]:
    """Ask through the backend as the web app does; return the `done` answer."""
    status, body = _request(
        f"{backend}/api/v1/queries",
        method="QUERY",
        data={"question": QUESTION},
        headers={
            "X-Request-ID": request_id,
            "X-Docqa-Dev-User": DEV_USER,
            "Idempotency-Key": f"verify-{uuid.uuid4().hex}",
            "Accept": "text/event-stream",
        },
    )
    if status != HTTP_OK or not isinstance(body, str):
        return None, f"QUERY /api/v1/queries -> HTTP {status}: {body}"
    events = sse_events(body)
    names = [name for name, _ in events]
    if not names or names[0] != "query" or names[-1] != "done" or "delta" not in names:
        return None, f"unexpected stream events {names}"
    answer: dict[str, Any] = events[-1][1]
    titles = [c.get("documentTitle") for c in answer.get("citations", [])]
    if answer.get("abstained") or not titles or not all(titles):
        return None, f"expected a cited answer with document titles, got {answer}"
    return answer, f"backend streamed {len(names)} events; cited {sorted(set(titles))}"


def rate(backend: str, answer_id: str) -> tuple[bool, str]:
    """Rate the answer as helpful."""
    status, body = _request(
        f"{backend}/api/v1/answers/{answer_id}/feedback",
        method="PUT",
        data={"rating": "up"},
        headers={"X-Docqa-Dev-User": DEV_USER},
    )
    ok = status == HTTP_OK and isinstance(body, dict) and body.get("rating") == "up"
    return ok, "rating stored" if ok else f"feedback -> HTTP {status}: {body}"


def langfuse_check(langfuse: str, auth: str, trace_id: str) -> Check:
    """The answer's trace has retrieval, generation and the user_feedback score."""
    headers = {"Authorization": f"Basic {auth}"}

    def check() -> tuple[bool, str]:
        status, trace = _request(f"{langfuse}/api/public/traces/{trace_id}", headers=headers)
        if status != HTTP_OK or not isinstance(trace, dict):
            return False, f"no Langfuse trace {trace_id} yet (HTTP {status})"
        names = sorted(o.get("name") for o in trace.get("observations", []))
        scores = {s.get("name"): s.get("value") for s in trace.get("scores", [])}
        if names != ["llm.generate", "retrieval"]:
            return False, f"Langfuse trace {trace_id} has observations {names}"
        if scores.get("user_feedback") != 1:
            return False, f"Langfuse trace {trace_id} has scores {scores}"
        return True, f"Langfuse trace {trace_id}: retrieval, llm.generate, user_feedback=1"

    return check


def prometheus_check(grafana: str, metric: str, service: str) -> Check:
    """`metric` has samples from `service`."""

    def check() -> tuple[bool, str]:
        query = urlencode({"query": f'sum({metric}{{service_name="{service}"}})'})
        status, body = _request(
            f"{grafana}/api/datasources/proxy/uid/prometheus/api/v1/query?{query}"
        )
        result = (body or {}).get("data", {}).get("result", []) if isinstance(body, dict) else []
        if status != HTTP_OK or not result or float(result[0]["value"][1]) < 1:
            return False, f"no {metric} samples from {service} yet"
        return True, f"Prometheus: {metric} from {service} = {result[0]['value'][1]}"

    return check


def postgres_check(grafana: str, query_id: str) -> Check:
    """The analytics views, read by Grafana, show the query answered with its latency."""
    uuid.UUID(query_id)  # only a UUID is ever put into the SQL below

    def check() -> tuple[bool, str]:
        sql = (
            "SELECT a.citation_count, a.abstained, q.status, q.latency_ms"  # noqa: S608 - UUID
            " FROM analytics.queries q JOIN analytics.answers a USING (query_id)"
            f" WHERE q.query_id = '{query_id}'"
        )
        payload = {
            "from": "now-1h",
            "to": "now",
            "queries": [
                {
                    "refId": "A",
                    "datasource": {"uid": "docqa-analytics"},
                    "rawSql": sql,
                    "format": "table",
                }
            ],
        }
        status, body = _request(f"{grafana}/api/ds/query", method="POST", data=payload)
        try:
            values = body["results"]["A"]["frames"][0]["data"]["values"]
            citations, abstained, query_status, latency = (column[0] for column in values)
        except (KeyError, IndexError, TypeError, ValueError):
            return False, f"analytics views have no row for query {query_id} yet (HTTP {status})"
        if query_status != "answered" or abstained or not latency:
            return False, f"query {query_id}: status={query_status} latency={latency}"
        return True, f"Grafana analytics: answered, {citations} citations, {latency} ms"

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
    """Ask and rate once, then wait for every signal to show up."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backend", default="http://localhost:3000")
    parser.add_argument("--grafana", default="http://localhost:3002")
    parser.add_argument("--langfuse", default="http://localhost:3001")
    parser.add_argument("--langfuse-public-key", default="pk-lf-docqa-local")
    parser.add_argument("--langfuse-secret-key", default="sk-lf-docqa-local")
    parser.add_argument("--timeout", type=float, default=90.0, help="seconds to wait")
    args = parser.parse_args()

    answer, reason = ask(args.backend, f"analytics-check-{uuid.uuid4()}")
    _say(("OK: " if answer else "FAIL: ") + reason, error=answer is None)
    if answer is None:
        return 1
    ok, reason = rate(args.backend, answer["answerId"])
    _say(("OK: " if ok else "FAIL: ") + reason, error=not ok)
    if not ok:
        return 1
    auth = base64.b64encode(
        f"{args.langfuse_public_key}:{args.langfuse_secret_key}".encode()
    ).decode()
    checks = [
        langfuse_check(args.langfuse, auth, answer["queryId"]),
        prometheus_check(args.grafana, "docqa_query_duration_seconds_count", "docqa-backend"),
        prometheus_check(args.grafana, "docqa_answer_duration_seconds_count", "docqa-ai-api"),
        postgres_check(args.grafana, answer["queryId"]),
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
