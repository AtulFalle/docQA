-- Benchmark results (Discussion #179): the evidence behind the Grafana "Goal board".
--
-- `docqa-eval bench` writes one row per run, one row per goal checked, and time series samples
-- (for example worker memory while a large document ingests). Grafana reads them through the
-- docqa_analytics role, like the analytics views. Synthetic data only: no customer text.
--
-- The "bench" schema is outside what Prisma manages (public), so it does not show up as drift.

CREATE SCHEMA bench;
REVOKE ALL ON SCHEMA bench FROM PUBLIC;

-- One benchmark run: what was measured, on what, with which code and models.
CREATE TABLE bench.runs (
    id          uuid PRIMARY KEY DEFAULT uuidv7(),
    label       text        NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    git_commit  text,
    -- Machine (CPU, RAM, GPU, Docker memory) and configuration (fake or real models, corpus size).
    machine     jsonb       NOT NULL DEFAULT '{}',
    config      jsonb       NOT NULL DEFAULT '{}'
);

-- One goal checked in a run (G1.2, G3.1, ...): the measured value against its target.
CREATE TABLE bench.results (
    run_id    uuid        NOT NULL REFERENCES bench.runs (id) ON DELETE CASCADE,
    goal      text        NOT NULL,
    metric    text        NOT NULL,
    value     double precision,
    unit      text        NOT NULL,
    target_op text        NOT NULL CHECK (target_op IN ('<=', '>=', '==')),
    target    double precision NOT NULL,
    status    text        NOT NULL CHECK (status IN ('pass', 'fail', 'error')),
    details   jsonb       NOT NULL DEFAULT '{}',
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, goal)
);

-- Time series captured during a run, for evidence panels (memory over time, latency over load).
CREATE TABLE bench.samples (
    run_id   uuid             NOT NULL REFERENCES bench.runs (id) ON DELETE CASCADE,
    series   text             NOT NULL,
    at       timestamptz      NOT NULL,
    value    double precision NOT NULL,
    unit     text             NOT NULL
);
CREATE INDEX ix_bench_samples_run_series ON bench.samples (run_id, series, at);

GRANT USAGE ON SCHEMA bench TO docqa_analytics;
GRANT SELECT ON ALL TABLES IN SCHEMA bench TO docqa_analytics;
