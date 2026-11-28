# docqa-ai-api

Internal AI service (FastAPI): retrieval and answer generation. It is called only by the NestJS backend (`apps/backend`) over internal HTTP and is never exposed to browsers; auth, tenancy and ACLs are enforced by the backend, which passes the principal on.

Run locally: `uvicorn docqa_ai_api.main:app --reload --port 8001` (compose publishes it on 8001).

Endpoints: `/healthz`, `/readyz`, `/v1/info`, `POST /v1/query`, `POST /v1/query/stream`.

- `POST /v1/query` returns the whole answer as JSON.
- `POST /v1/query/stream` returns server-sent events: `delta` events with the model's raw text as it is written, then `done` with the checked answer (the same body as `/v1/query`). If answering fails after the stream started, the last event is `error` with the error envelope. Clients show the deltas, then replace them with `done`'s text, because citations are only checked and renumbered at the end.
- With `query_id` in the body (the backend's `queries` row), ai-api stores the answer, its citations and usage (ADR 0006 §4.2) and returns `answer_id`. A query of another tenant or user is a 404.

## How a query is answered

`container.py` is the composition root. It builds every provider by name from `settings.providers` (fakes by default, see `config/docqa.example.yaml`) and wires three services:

- `Retriever`: embed the question, search with the tenant and principal-set pre-filter (ADR 0006), rerank.
- `Answerer`: keep sources above `answering.min_score`, number them as untrusted data in the prompt, call the LLM, keep only citations to retrieved sources (renumbered 1, 2, 3, ...), or abstain. An abstention never calls the model with an empty context.
- `Indexer`: parse, chunk, embed with the section path as a contextual header, replace the document's chunks.

Errors use the backend's envelope (`statusCode`, `error`, `message`, `requestId`): 401 without a trusted principal, 429/502/503/504 for model provider failures. Server errors get a generic message.

## What an answer reports

Each answer is observed by an `AnswerRun` (`observability/`), which the answerer reports retrieval and generation to:

- **Metrics** (OTLP to Prometheus): `docqa_answer_duration_seconds` by outcome (`answered`, `abstained`, `error`, `cancelled`) and `streamed`, `docqa_answer_time_to_first_token_seconds`, `docqa_retrieval_duration_seconds`, `docqa_retrieval_sources`, `docqa_llm_duration_seconds` and `docqa_llm_tokens_total` by model and direction.
- **Spans** `answer.retrieve` and `llm.generate` under the request's trace in Tempo.
- **A Langfuse trace** with a retrieval span and a generation, when `langfuse.enabled` (compose turns it on). Its id is the `query_id` when there is one. Prompts and answers are included only with `langfuse.capture_content` (local only).

See `docs/engineering/observability.md` for the conventions, the analytics views and the Grafana dashboard. `make verify-analytics` checks it all against the running stack.

## Seeding Postgres

`make seed` (or `python -m docqa_ai_api.seed eval/corpus/sample`) writes the dev tenant to Postgres: the eval seed users `u_hr_1` (hr), `u_legal_1` (legal) and `u_eng_1`, their groups, the six documents with ACLs, and their chunks. It uses the same parser, chunker and ids as the in-memory corpus, so every citation points at a real row. It replaces the dev tenant each time and only runs with `DOCQA_ENV=local`.

## Trying it locally

With `DOCQA_INTERNAL_AUTH=dev_headers` and `DOCQA_DEV_CORPUS_DIR=eval/corpus/sample` (compose sets both; both are refused unless `DOCQA_ENV=local`), the sample corpus is indexed at startup. Ids are derived with `uuid5` in `dev_corpus.py`, so the same names always give the same UUIDs:

```bash
python - <<'PY'
from docqa_ai_api.dev_corpus import dev_tenant_id, dev_user_id, dev_group_id
print(dev_tenant_id("tenant_demo"), dev_user_id("tenant_demo", "asha"), dev_group_id("tenant_demo", "hr"))
PY

curl -s localhost:8001/v1/query -H 'content-type: application/json' \
  -H "X-Docqa-Tenant-Id: <tenant>" -H "X-Docqa-User-Id: <user>" -H "X-Docqa-Group-Ids: <hr group>" \
  -d '{"question": "How many years of Python experience does Priya Sharma have?"}'
```

Without the `hr` group, the résumés are invisible and the same question abstains or cites other documents.
