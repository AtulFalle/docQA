-- Local only: the login Grafana uses for product analytics (Discussion #164, D2).
-- The Prisma migration 20261128000000_analytics_views grants it read access to the views in the
-- "analytics" schema and nothing else. Elsewhere, infra creates the login and its secret.
-- On an existing postgres_data volume, run this once by hand:
--   docker compose -f infra/docker/docker-compose.yml exec postgres \
--     psql -U docqa -d docqa -f /docker-entrypoint-initdb.d/02-analytics-role.sql

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'docqa_analytics') THEN
        CREATE ROLE docqa_analytics LOGIN PASSWORD 'docqa_analytics';
    ELSE
        ALTER ROLE docqa_analytics LOGIN PASSWORD 'docqa_analytics';
    END IF;
END
$$;
