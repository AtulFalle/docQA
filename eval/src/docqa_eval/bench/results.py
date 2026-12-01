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
            (label, git_commit, json.dumps(machine), json.dumps(config)),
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

    def finish_run(self, run_id: str) -> None:
        """Mark the run finished."""
        self._conn.execute("UPDATE bench.runs SET finished_at = now() WHERE id = %s", (run_id,))
