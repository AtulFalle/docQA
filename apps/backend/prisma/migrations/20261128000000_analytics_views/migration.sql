-- Product analytics read path (Discussion #164, decision D2).
--
-- Grafana reads these views through the docqa_analytics role, so analytics need no extra
-- store until volume calls for ClickHouse. The views are the only cross-tenant read path:
--
--   * They expose ids, counts, timings, models, statuses and document titles. Never question,
--     answer, quote, prompt, comment or chunk text.
--   * They are owned by docqa_owner (BYPASSRLS), so they see every tenant. docqa_analytics may
--     read these views and nothing else: no table grants, no RLS context.
--   * They live in the "analytics" schema, outside what Prisma manages (public), so they do not
--     show up as schema drift.
--
-- Infra grants LOGIN and a password to docqa_analytics, as for the other roles. Locally,
-- infra/docker/postgres-init creates it with LOGIN before this runs.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'docqa_analytics') THEN
        CREATE ROLE docqa_analytics NOLOGIN;
    END IF;
END
$$;

CREATE SCHEMA analytics;
REVOKE ALL ON SCHEMA analytics FROM PUBLIC;

-- One row per question. An answer arrives in analytics.answers when ai-api stores it.
CREATE VIEW analytics.queries AS
SELECT
    q.id AS query_id,
    q.tenant_id,
    t.slug AS tenant,
    q.user_id,
    q.created_at,
    q.source,
    q.status,
    q.retrieved_count,
    q.latency_ms,
    q.time_to_first_token_ms,
    cardinality(q.document_ids) > 0 AS scoped_to_documents
FROM queries q
JOIN tenants t ON t.id = q.tenant_id;

-- One row per answer. An answer with no citation is an abstention (ai-api never stores an
-- answer without citations otherwise).
CREATE VIEW analytics.answers AS
SELECT
    a.id AS answer_id,
    a.tenant_id,
    t.slug AS tenant,
    a.query_id,
    q.user_id,
    a.created_at,
    a.provider,
    a.model,
    a.prompt_version,
    count(c.id)::integer AS citation_count,
    count(c.id) = 0 AS abstained,
    q.source,
    q.latency_ms,
    q.time_to_first_token_ms
FROM answers a
JOIN tenants t ON t.id = a.tenant_id
JOIN queries q ON q.tenant_id = a.tenant_id AND q.id = a.query_id
LEFT JOIN citations c ON c.tenant_id = a.tenant_id AND c.answer_id = a.id
GROUP BY a.id, t.slug, q.user_id, q.source, q.latency_ms, q.time_to_first_token_ms;

-- One row per citation, with the cited document's title.
CREATE VIEW analytics.cited_documents AS
SELECT
    c.created_at,
    c.tenant_id,
    t.slug AS tenant,
    c.answer_id,
    c.document_id,
    d.title AS document_title,
    c.score
FROM citations c
JOIN tenants t ON t.id = c.tenant_id
LEFT JOIN documents d ON d.tenant_id = c.tenant_id AND d.id = c.document_id;

-- One row per provider call: tokens and cost by model.
CREATE VIEW analytics.usage AS
SELECT
    u.occurred_at,
    u.tenant_id,
    t.slug AS tenant,
    u.kind,
    u.source,
    u.provider,
    u.model,
    u.input_tokens,
    u.output_tokens,
    u.units,
    u.cost_micros,
    u.currency,
    u.user_id,
    u.query_id
FROM usage_events u
JOIN tenants t ON t.id = u.tenant_id;

-- One row per rating. The free-text comment stays out.
CREATE VIEW analytics.feedback AS
SELECT
    f.created_at,
    f.tenant_id,
    t.slug AS tenant,
    f.answer_id,
    f.user_id,
    f.rating,
    f.reason
FROM feedback f
JOIN tenants t ON t.id = f.tenant_id;

-- One row per live document version: ingestion status, size and duration.
CREATE VIEW analytics.document_versions AS
SELECT
    v.id AS document_version_id,
    v.tenant_id,
    t.slug AS tenant,
    v.document_id,
    v.created_at,
    v.status,
    v.size_bytes,
    v.page_count,
    v.ocr_page_count,
    v.detected_mime,
    v.parser,
    v.error_code,
    v.rejection_reason,
    v.ingested_at,
    extract(EPOCH FROM v.ingested_at - v.created_at)::double precision AS ingest_seconds
FROM document_versions v
JOIN tenants t ON t.id = v.tenant_id
WHERE v.deleted_at IS NULL;

-- The views run with their owner's rights: docqa_owner reads the base tables across tenants.
GRANT SELECT ON
    "tenants", "queries", "answers", "citations", "documents", "document_versions", "feedback",
    "usage_events"
    TO docqa_owner;

ALTER VIEW analytics.queries OWNER TO docqa_owner;
ALTER VIEW analytics.answers OWNER TO docqa_owner;
ALTER VIEW analytics.cited_documents OWNER TO docqa_owner;
ALTER VIEW analytics.usage OWNER TO docqa_owner;
ALTER VIEW analytics.feedback OWNER TO docqa_owner;
ALTER VIEW analytics.document_versions OWNER TO docqa_owner;

GRANT USAGE ON SCHEMA analytics TO docqa_analytics;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO docqa_analytics;

ALTER ROLE docqa_analytics SET statement_timeout = '30s';
