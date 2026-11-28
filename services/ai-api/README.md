# docqa-ai-api

Internal AI service (FastAPI): retrieval and answer generation. It is called only by the NestJS backend (`apps/backend`) over internal HTTP and is never exposed to browsers; auth, tenancy and ACLs are enforced by the backend, which passes the principal on.

Run locally: `uvicorn docqa_ai_api.main:app --reload --port 8001` (compose publishes it on 8001).

Endpoints: `/healthz`, `/readyz`, `/v1/info`, `POST /v1/query`.

## How a query is answered

`container.py` is the composition root. It builds every provider by name from `settings.providers` (fakes by default, see `config/docqa.example.yaml`) and wires three services:

- `Retriever`: embed the question, search with the tenant and principal-set pre-filter (ADR 0006), rerank.
- `Answerer`: keep sources above `answering.min_score`, number them as untrusted data in the prompt, call the LLM, keep only citations to retrieved sources (renumbered 1, 2, 3, ...), or abstain. An abstention never calls the model with an empty context.
- `Indexer`: parse, chunk, embed with the section path as a contextual header, replace the document's chunks.

Errors use the backend's envelope (`statusCode`, `error`, `message`, `requestId`): 401 without a trusted principal, 429/502/503/504 for model provider failures. Server errors get a generic message.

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
