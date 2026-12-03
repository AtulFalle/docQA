"""Writes benchmark evidence to the ``bench`` schema that Grafana's Goal board reads.

One ``bench.runs`` row per run, one ``bench.results`` row per goal checked (value, target,
pass/fail), and ``bench.samples`` for time series such as worker memory.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import psycopg

TargetOp = Literal["<=", ">=", "=="]
# Issuer of AUTH_MODE=dev users (apps/backend/src/auth/dev-users.service.ts DEV_ISSUER).
DEV_ISSUER = "docqa-dev"


@dataclass(frozen=True)
class GoalResult:
    """One goal checked: the measured value against its target."""

    goal: str
    metric: str
    value: float | None
    unit: str
    target_op: TargetOp
    target: float
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def status(self) -> str:
        """``pass`` or ``fail`` against the target; ``error`` when nothing was measured."""
        if self.value is None:
            return "error"
        ok = {
            "<=": self.value <= self.target,
            ">=": self.value >= self.target,
            "==": self.value == self.target,
        }[self.target_op]
        return "pass" if ok else "fail"


class ResultsStore:
    """A benchmark run's rows, written as they are produced."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        """Write through ``conn`` (autocommit), for example from ``ResultsStore.connect``."""
        self._conn = conn

    @classmethod
    def connect(cls, dsn: str) -> "ResultsStore":
        """Connect to the docQA database (owner or a role with write access to ``bench``)."""
        return cls(psycopg.connect(dsn, autocommit=True))

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()

    def start_run(
        self, label: str, *, git_commit: str | None, machine: dict[str, Any], config: dict[str, Any]
    ) -> str:
        """Insert the run row and return its id."""
        row = self._conn.execute(
            "INSERT INTO bench.runs (label, git_commit, machine, config)"
            " VALUES (%s, %s, %s::jsonb, %s::jsonb) RETURNING id",
            (label, git_commit, json.dumps(machine), json.dumps(config, default=str)),
        ).fetchone()
        if row is None:
            raise RuntimeError("bench.runs insert returned no id")
        return str(row[0])

    def record(self, run_id: str, result: GoalResult) -> None:
        """Insert or replace one goal's result."""
        self._conn.execute(
            "INSERT INTO bench.results (run_id, goal, metric, value, unit, target_op, target,"
            " status, details) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)"
            " ON CONFLICT (run_id, goal) DO UPDATE SET value = EXCLUDED.value,"
            " status = EXCLUDED.status, details = EXCLUDED.details, recorded_at = now()",
            (
                run_id,
                result.goal,
                result.metric,
                result.value,
                result.unit,
                result.target_op,
                result.target,
                result.status,
                json.dumps(result.details),
            ),
        )

    def samples(
        self, run_id: str, series: str, unit: str, points: Iterable[tuple[datetime, float]]
    ) -> None:
        """Insert a time series."""
        rows = [(run_id, series, at, value, unit) for at, value in points]
        if rows:
            with self._conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO bench.samples (run_id, series, at, value, unit)"
                    " VALUES (%s, %s, %s, %s, %s)",
                    rows,
                )

    def corpus_size(self) -> dict[str, int]:
        """Documents and chunks currently indexed, across tenants (the bench role bypasses RLS)."""
        row = self._conn.execute(
            "SELECT (SELECT count(*) FROM documents WHERE deleted_at IS NULL),"
            " (SELECT count(*) FROM chunks)"
        ).fetchone()
        documents, chunks = row if row is not None else (0, 0)
        return {"documents": int(documents), "chunks": int(chunks)}

    def raise_tenant_limits(self, dev_user: str, limits: dict[str, int]) -> str:
        """Bench setup: raise ``tenant_settings`` limits for the dev user's tenant; return its id.

        The product defaults (10,000 documents, 5 parallel uploads per user, 1,000 queued jobs)
        are per-tenant settings; a scale benchmark raises them for its own tenant only.
        """
        row = self._conn.execute(
            "SELECT tenant_id FROM users WHERE external_subject = %s LIMIT 1", (dev_user,)
        ).fetchone()
        if row is None:
            raise RuntimeError(f"no user {dev_user!r}: run the seed first")
        columns = ", ".join(limits)
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in limits)
        self._conn.execute(
            f"INSERT INTO tenant_settings (tenant_id, {columns}) VALUES (%s{', %s' * len(limits)})"  # noqa: S608 - fixed column names
            f" ON CONFLICT (tenant_id) DO UPDATE SET {updates}",
            (row[0], *limits.values()),
        )
        return str(row[0])

    def ensure_dev_tenant(self, slug: str, subject: str) -> str:
        """Bench setup: create a second tenant with one ``AUTH_MODE=dev`` user; return its id.

        The seed creates one tenant; scenarios that compare tenants need another. The user
        matches the backend's dev lookup (issuer ``docqa-dev``, ``external_subject``).
        """
        row = self._conn.execute(
            "INSERT INTO tenants (slug, name) VALUES (%s, %s)"
            " ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name RETURNING id",
            (slug, slug),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"tenant {slug!r} upsert returned no id")
        self._conn.execute(
            "INSERT INTO users (tenant_id, idp_issuer, external_subject, display_name)"
            " VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (tenant_id, idp_issuer, external_subject) DO NOTHING",
            (row[0], DEV_ISSUER, subject, subject),
        )
        return str(row[0])

    def unfinished_jobs(self, tenant_id: str) -> int:
        """Jobs of the tenant that have not finished yet (queued, admitted or running)."""
        row = self._conn.execute(
            "SELECT count(*) FROM jobs WHERE tenant_id = %s AND finished_at IS NULL", (tenant_id,)
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def details(self, run_id: str, goal: str) -> dict[str, Any]:
        """The details recorded for ``goal`` in an earlier run (empty when there are none)."""
        row = self._conn.execute(
            "SELECT details FROM bench.results WHERE run_id = %s AND goal = %s", (run_id, goal)
        ).fetchone()
        return dict(row[0]) if row is not None and row[0] else {}

    def smallest_corpus_value(self, goal: str, *, max_chunks: int) -> tuple[float, int] | None:
        """The latest ``goal`` value from a run whose corpus had at most ``max_chunks`` chunks.

        Returns the value and that corpus's chunk count: the baseline G3.3 compares against.
        """
        row = self._conn.execute(
            "SELECT value, (details->>'chunks')::bigint FROM bench.results"
            " WHERE goal = %s AND value IS NOT NULL AND (details->>'chunks')::bigint <= %s"
            " ORDER BY recorded_at DESC LIMIT 1",
            (goal, max_chunks),
        ).fetchone()
        return (float(row[0]), int(row[1])) if row is not None else None

    def finish_run(self, run_id: str) -> None:
        """Mark the run finished."""
        self._conn.execute("UPDATE bench.runs SET finished_at = now() WHERE id = %s", (run_id,))
