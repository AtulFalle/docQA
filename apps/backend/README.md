# backend

NestJS 12 public API and system of record for DocQA. Global prefix `/api`, URI versioning (default `v1`).
Calls the internal Python AI service at `AI_SERVICE_URL`.

## Endpoints

| Method | Path                  | Description                                                        |
| ------ | --------------------- | ------------------------------------------------------------------ |
| GET    | `/api/v1/health`      | Liveness, no dependencies. `{ "status": "ok" }`                    |
| GET    | `/api/v1/health/ready`| Readiness: database ping + AI service `GET /healthz` (503 if down) |
| GET    | `/api/v1/info`        | `{ service, version, environment }`                                |
| QUERY  | `/api/v1/queries`     | Ask a question; the answer streams back as server-sent events      |
| PUT    | `/api/v1/answers/{id}/feedback` | Rate an answer to your own question (`up` or `down`)     |
| GET    | `/api/v1/dev/users`   | Seeded users to act as (`AUTH_MODE=dev`, local only)               |

### Asking: `QUERY /api/v1/queries`

`QUERY` (RFC 10008) is a safe, idempotent request with a body. The reply is one `text/event-stream`:
`query` (the stored query id), `delta` events with model text as it is written, then `done` (the checked
answer with document titles on the citations) or `error` (the error envelope). A `: ping` comment every
15 s keeps proxies from closing a quiet stream.

- **Before streaming** the request can fail as normal JSON: 400 (invalid question or
  `Idempotency-Key`), 401 (no user), 409 (the same `Idempotency-Key` is still being answered), 429
  (more than `QUERY_RATE_LIMIT_PER_MINUTE` questions this minute, with `Retry-After`).
- **Redis** holds the per-user rate limit and the `Idempotency-Key` claims, so they hold across
  backend instances. A retry with the same key replays the stored answer without asking ai-api again.
- **Postgres:** the backend writes the `queries` row, ai-api stores the answer for it (ADR 0006 §4.2),
  and the backend records the outcome, latency and time to first token.
- **The browser leaving** aborts the ai-api call and marks the query failed.
- **Metrics:** `docqa_query_duration_seconds` by outcome, `docqa_query_time_to_first_token_seconds`,
  `docqa_query_rejected_total` by reason, `docqa_feedback_total` by rating.

```bash
curl -N -X QUERY localhost:3000/api/v1/queries -H 'content-type: application/json' \
  -H 'X-Docqa-Dev-User: u_hr_1' -d '{"question": "How many days of annual leave do employees get?"}'
```

Feedback is stored in `feedback` and sent to Langfuse as the `user_feedback` score (1 or 0) on the
answer's trace, whose id is the query id. Comments stay in Postgres.

### Who is asking (`AUTH_MODE`)

`dev` (local only; refused unless `APP_ENV=local`) trusts the `X-Docqa-Dev-User` header naming a user
written by `make seed` (`u_hr_1`, `u_legal_1`, `u_eng_1`). `oidc` is the default and, until Keycloak
lands (M8), refuses every guarded request.

Errors use the `ApiErrorResponse` envelope (`statusCode`, `error`, `message`, `requestId`). `X-Request-ID` is echoed or generated.

## Environment variables

| Variable                      | Default                 | Notes                                  |
| ----------------------------- | ----------------------- | -------------------------------------- |
| `NODE_ENV`                    | `development`           | `development`, `test`, `production`    |
| `PORT`                        | `3000`                  |                                        |
| `DATABASE_URL`                | required                | Postgres URL                           |
| `AI_SERVICE_URL`              | `http://localhost:8001` |                                        |
| `LOG_LEVEL`                   | `info`                  | pino level                             |
| `SERVICE_NAME`                | `docqa-backend`         | Also OTel service name                 |
| `APP_VERSION`                 | `0.1.0`                 |                                        |
| `OTEL_ENABLED`                | `false`                 | Enables OpenTelemetry tracing          |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset                   | OTLP gRPC endpoint                     |
| `AUTH_MODE`                   | `oidc`                  | `dev` only with `APP_ENV=local`        |
| `REDIS_URL`                   | `redis://localhost:6379/0` | Rate limits and idempotency keys    |
| `QUERY_RATE_LIMIT_PER_MINUTE` | `20`                    | Questions per user per minute          |
| `QUERY_TIMEOUT_MS`            | `120000`                | Longest an answer may take             |
| `IDEMPOTENCY_TTL_SECONDS`     | `86400`                 | How long a key replays its answer      |
| `LANGFUSE_HOST`               | `http://localhost:3001` | Feedback scores                        |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | unset   | Both or neither; unset turns scores off |

## Prisma workflow

Prisma is the source of truth for the Postgres schema.

1. Edit `prisma/schema.prisma`.
2. `pnpm db:migrate:dev` and commit the generated migration SQL.
3. New tenant-scoped tables (anything with `tenant_id`) must enable and force RLS and add the `tenant_isolation` policy
   (`tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid`, as USING and WITH CHECK) in the migration.
4. Update the Python mirror (`libs/py-core/src/docqa_core/db/models/`) in the same PR; a CI contract test compares them.

Other commands: `pnpm db:generate`, `pnpm db:migrate` (deploy), `pnpm db:drift`. The client is generated into
`src/generated/` (git-ignored) by the `prisma-generate` target, which build/serve/test/lint/typecheck depend on.
Use `PrismaService.withTenant(tenantId, tx => ...)` for tenant-scoped queries.

## Running

```
export DATABASE_URL=postgresql://user:pass@localhost:5432/docqa
pnpm db:migrate
pnpm start:backend
```

Docker: `docker build -f apps/backend/Dockerfile .` (runtime image); `--target migrate` for the migration runner.

## Tests

- Unit: `pnpm nx test backend`
- Typecheck: `pnpm nx typecheck backend`
- e2e (needs DATABASE_URL for serve): `pnpm nx e2e backend-e2e`
