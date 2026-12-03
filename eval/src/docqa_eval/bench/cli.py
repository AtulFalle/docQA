"""``docqa-bench``: run benchmark scenarios against the running stack and record the evidence.

Results go to the ``bench`` schema, shown on the Grafana "docQA · Goal board" dashboard
(Discussion #179). Example, with the stack up and ``make seed`` done (``AUTH_MODE=dev``):

    uv run docqa-bench large-docs --label "laptop, fake models" --large-pages 5000
"""

import argparse
import json
import os
import platform
import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Any

from docqa_eval.bench import (
    cache,
    ci_guard,
    fairness,
    large_docs,
    many_docs,
    query_latency,
    resilience,
    routing,
    security,
    spelling,
)
from docqa_eval.bench.client import BackendClient, BenchError
from docqa_eval.bench.results import GoalResult, ResultsStore

DEFAULT_DSN = "postgresql://docqa:docqa@localhost:5432/docqa"
STATUS_MARK = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docqa-bench", description=__doc__.splitlines()[0])
    parser.add_argument("--backend", default="http://localhost:3000")
    parser.add_argument("--dsn", default=DEFAULT_DSN, help="docQA database (writes bench.*)")
    parser.add_argument("--dev-user", default="u_eng_1", help="seeded user (AUTH_MODE=dev)")
    parser.add_argument("--token", default=None, help="bearer token instead (AUTH_MODE=oidc)")
    parser.add_argument("--label", required=True, help="what this run is, shown on Grafana")
    parser.add_argument(
        "--models", choices=["fake", "real"], default="fake", help="which providers the stack runs"
    )
    sub = parser.add_subparsers(dest="scenario", required=True)
    large = sub.add_parser("large-docs", help="G1: one huge PDF, flat memory, throughput")
    large.add_argument("--small-pages", type=int, default=100)
    large.add_argument("--large-pages", type=int, default=5000)
    large.add_argument("--worker-container", default="docqa-worker-1")
    large.add_argument("--timeout", type=float, default=3600, help="seconds per document")
    many = sub.add_parser("many-docs", help="G2: bulk-ingest many small documents")
    many.add_argument("--count", type=int, default=1000)
    many.add_argument("--pages", type=int, default=5, help="pages per document")
    many.add_argument("--uploaders", type=int, default=8)
    many.add_argument("--timeout", type=float, default=3600, help="seconds per job")
    many.add_argument("--grafana", default="http://localhost:3002")
    many.add_argument("--memory-limit-gib", type=float, default=11.0)
    fair = sub.add_parser("fairness", help="G2.3: another tenant's job behind one's backlog")
    fair.add_argument("--backlog", type=int, default=2000, help="tenant A's documents")
    fair.add_argument("--uploaders", type=int, default=8)
    fair.add_argument("--timeout", type=float, default=3600, help="seconds per job")
    query = sub.add_parser("query-latency", help="G3: retrieval latency alone and under load")
    query.add_argument("--sequential", type=int, default=200)
    query.add_argument("--users", type=int, default=50)
    query.add_argument("--seconds", type=float, default=60)
    query.add_argument("--grafana", default="http://localhost:3002")
    query.add_argument("--ingest-docs", type=int, default=500, help="G2.4; 0 skips it")
    query.add_argument("--broad-user", default="u_hr_1", help="G3.4 comparison user")
    typos = sub.add_parser("spelling", help="G8: recall of questions with typos, correction time")
    typos.add_argument("--documents", type=int, default=spelling.MAX_DOCUMENTS)
    typos.add_argument("--settle", type=float, default=65, help="seconds before asking")
    typos.add_argument("--grafana", default="http://localhost:3002")
    _add_new_scenarios(sub)
    ci_guard.add_arguments(sub.add_parser("ci-guard", help="G7.3: CI-scale retrieval p95 guard"))
    return parser


def _add_new_scenarios(sub: Any) -> None:
    """Subcommands for G1.5, G1.6, G4, G5 and G6."""
    cached = sub.add_parser("cache", help="G4: repeats, cache hit rates, no leaks")
    cached.add_argument("--questions", type=int, default=50)
    cached.add_argument("--replay", type=int, default=200)
    cached.add_argument("--other-user", default="u_hr_1")
    cached.add_argument("--grafana", default="http://localhost:3002")
    route = sub.add_parser("routing", help="G5: mixed workload through the LLM router")
    route.add_argument("--questions", type=int, default=100)
    route.add_argument("--compare-to", default=None, help="run id of the single-model run")
    route.add_argument("--expect-fallback", action="store_true", help="G5.3 fault run")
    route.add_argument("--grafana", default="http://localhost:3002")
    secure = sub.add_parser("security", help="G6: attacks, poisoned and hidden-text documents")
    secure.add_argument("--uploaders", type=int, default=4)
    secure.add_argument("--grafana", default="http://localhost:3002")
    crash = sub.add_parser("crash-recovery", help="G1.5: restart the worker mid-document")
    crash.add_argument("--pages", type=int, default=1000)
    crash.add_argument("--worker-container", default="docqa-worker-1")
    crash.add_argument("--timeout", type=float, default=3600)
    big = sub.add_parser("big-upload", help="G1.6: 1 GiB upload, interrupted and resumed")
    big.add_argument("--size-mib", type=int, default=1024)


def _cli(argv: list[str]) -> str | None:
    result = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=30)  # noqa: S603
    return result.stdout.strip() or None if result.returncode == 0 else None


def machine() -> dict[str, Any]:
    """Where the run happened: host, Docker's CPU and memory limits."""
    docker = _cli(["docker", "info", "--format", "{{json .}}"])
    info: dict[str, Any] = json.loads(docker) if docker else {}
    return {
        "host": platform.node(),
        "os": platform.platform(),
        "cpus": os.cpu_count(),
        "docker_cpus": info.get("NCPU"),
        "docker_memory_gib": round(info.get("MemTotal", 0) / 1024**3, 1) or None,
    }


def report(results: list[GoalResult]) -> str:
    """A plain-text scorecard for the terminal."""
    lines = [
        f"{STATUS_MARK[r.status]:5}  {r.goal:6} {r.metric}: {r.value} {r.unit} "
        f"(target {r.target_op} {r.target})"
        for r in results
    ]
    met = sum(r.status == "pass" for r in results)
    lines.append(f"{met} / {len(results)} goals met")
    return "\n".join(lines)


def _scenario(args: argparse.Namespace, store: ResultsStore, run_id: str) -> list[GoalResult]:
    def new_client() -> BackendClient:
        return BackendClient(args.backend, dev_user=args.dev_user, token=args.token)

    def user_client(user: str) -> BackendClient:
        return BackendClient(args.backend, dev_user=user, token=args.token)

    if args.scenario in {
        "cache",
        "routing",
        "security",
        "crash-recovery",
        "big-upload",
        "ci-guard",
    }:
        return _new_scenarios(args, store, run_id, new_client, user_client)
    if args.scenario == "many-docs":
        config = many_docs.ManyDocsConfig(
            count=args.count,
            pages=args.pages,
            uploaders=args.uploaders,
            timeout_s=args.timeout,
            dev_user=args.dev_user,
            grafana=args.grafana,
            memory_limit_gib=args.memory_limit_gib,
        )
        return many_docs.run(new_client, store, run_id, config)
    if args.scenario == "fairness":
        return fairness.run(
            lambda user: BackendClient(args.backend, dev_user=user),
            store,
            run_id,
            fairness.FairnessConfig(
                backlog=args.backlog,
                uploaders=args.uploaders,
                timeout_s=args.timeout,
                dev_user=args.dev_user,
            ),
        )
    if args.scenario == "query-latency":
        query = query_latency.QueryConfig(
            sequential=args.sequential,
            users=args.users,
            load_seconds=args.seconds,
            grafana=args.grafana,
            ingest_docs=args.ingest_docs,
            broad_user=args.broad_user,
        )
        return query_latency.run(new_client, store, run_id, query, user_client)
    if args.scenario == "spelling":
        typos = spelling.SpellingConfig(
            documents=args.documents, settle_s=args.settle, grafana=args.grafana
        )
        return spelling.run(new_client, store, run_id, typos)
    client = new_client()
    try:
        return large_docs.run(
            client,
            store,
            run_id,
            large_docs.LargeDocsConfig(
                small_pages=args.small_pages,
                large_pages=args.large_pages,
                worker_container=args.worker_container,
                timeout_s=args.timeout,
            ),
        )
    finally:
        client.close()


def _new_scenarios(
    args: argparse.Namespace,
    store: ResultsStore,
    run_id: str,
    new_client: Callable[[], BackendClient],
    user_client: Callable[[str], BackendClient],
) -> list[GoalResult]:
    """cache, routing, security, crash-recovery, big-upload and ci-guard."""
    if args.scenario == "ci-guard":
        return ci_guard.run(new_client, store, run_id, ci_guard.from_args(args))
    if args.scenario == "cache":
        config = cache.CacheConfig(
            questions=args.questions,
            replay=args.replay,
            user=args.dev_user,
            other_user=args.other_user,
            grafana=args.grafana,
        )
        return cache.run(user_client, store, run_id, config)
    if args.scenario == "routing":
        return routing.run(
            new_client,
            store,
            run_id,
            routing.RoutingConfig(
                questions=args.questions,
                compare_to=args.compare_to,
                expect_fallback=args.expect_fallback,
                grafana=args.grafana,
            ),
        )
    if args.scenario == "security":
        config_s = security.SecurityConfig(
            user=args.dev_user, uploaders=args.uploaders, grafana=args.grafana
        )
        return security.run(new_client, store, run_id, config_s)
    client = new_client()
    try:
        if args.scenario == "crash-recovery":
            crash = resilience.CrashConfig(
                pages=args.pages, worker_container=args.worker_container, timeout_s=args.timeout
            )
            return resilience.crash_recovery(client, store, run_id, crash)
        return resilience.big_upload(
            client, store, run_id, resilience.UploadConfig(size_mib=args.size_mib)
        )
    finally:
        client.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Run one scenario; exit 0 when every goal passed, 1 when any failed, 2 on errors."""
    args = _parser().parse_args(argv)
    store = ResultsStore.connect(args.dsn)
    commit = _cli(["git", "rev-parse", "--short", "HEAD"])
    settings = {k: v for k, v in vars(args).items() if k not in {"dsn", "token", "label"}}
    run_id = store.start_run(args.label, git_commit=commit, machine=machine(), config=settings)
    try:
        results = _scenario(args, store, run_id)
    except BenchError as exc:
        sys.stderr.write(f"bench failed: {exc}\n")
        return 2
    finally:
        store.finish_run(run_id)
        store.close()
    sys.stdout.write(report(results) + f"\nrun {run_id}\n")
    return 0 if all(r.status == "pass" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
