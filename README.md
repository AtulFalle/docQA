# docQA

Production retrieval-augmented question answering over large document volumes. Users ask questions and get answers that cite the source passages, and every answer respects per-document access control.

The project's focus is scale: very large documents and very many documents without slowing down the people asking questions, with a safe and efficient query path (screening, caching, model routing). The goals, targets and order of work are in [Discussion #179](https://github.com/AtulFalle/docQA/discussions/179).

## Architecture

The browser talks only to the Angular UI and the NestJS backend. The backend is the public API and the system of record; the Python AI services are internal and never exposed to browsers. Decision record: [ADR 0005](docs/adr/0005-angular-nestjs-python-ai-services.md).

| Part | Stack | Role |
|------|-------|------|
| `apps/web` | Angular 22 | Browser UI |
| `apps/backend` | NestJS 12, Prisma 7 | Public API (`/api/v1`), auth, tenancy, ACLs, Postgres schema and migrations |
| `services/ai-api` | FastAPI (internal, :8001) | Retrieval and answers |
| `services/ingestion-worker` | Temporal workers (Python) | Ingest: validate, extract, chunk, embed, index |
| `eval/` | Python | Golden dataset, metrics, CLI |
| `libs/shared/contracts` | TypeScript (`@docqa/contracts`) | Request and response types shared by web and backend |
| `libs/py-core` | Python (`docqa-core`) | Settings (env + YAML), provider registry, provider interfaces with fakes, domain types and errors, logging, telemetry, SQLAlchemy mirror of the schema |

### Request path

```
Browser
  -> Angular UI            dev: Angular proxy /api     prod: nginx /api
  -> NestJS backend        /api/v1 (auth, tenant, ACL)
  -> internal HTTP         only the backend calls ...
  -> Python ai-api         retrieval and answers (FastAPI)

Temporal -> ingestion-worker   validate -> extract -> chunk -> embed -> index
```

Stores: Postgres (tenants, documents, ACLs, chunks, jobs, audit log, with RLS), Qdrant (vectors filtered by tenant and ACL), Redis (cache, rate limits), RustFS / S3 (raw uploads). Traces and metrics go to OpenTelemetry and Grafana; LLM traces go to Langfuse.

Full design: `architecture/production-rag-plan-v1.md`. Decisions: `docs/adr/`. Milestone status: `docs/milestones/`. Engineering rules: `docs/engineering/`.

## Repository layout

```
docqa/
├── apps/web/                   Angular UI
├── apps/web-e2e/               Playwright end-to-end tests (API mocked)
├── apps/backend/               NestJS backend, Prisma schema and migrations (apps/backend/prisma)
├── apps/backend-e2e/           end-to-end tests against a running backend
├── libs/shared/contracts/      @docqa/contracts: shared TypeScript types
├── libs/py-core/               docqa-core: settings, registry, domain types, logging, telemetry, DB models
├── services/ai-api/            docqa-ai-api: internal FastAPI AI service
├── services/ingestion-worker/  docqa-workers: Temporal workflows and activities
├── eval/                       docqa-eval: golden dataset, metrics, CLI, sample corpus
├── infra/                      docker/docker-compose.yml and Postgres init scripts
├── tools/                      repo scripts
├── docs/                       ADRs, engineering standards, milestones
├── architecture/               architecture plan
├── .github/                    CI, CD, security, CodeQL, PR template
├── package.json, nx.json       pnpm workspace and Nx targets (TypeScript)
├── pyproject.toml              uv workspace root and shared Python tooling
├── Makefile                    Python shortcuts (make help)
└── .env.example                all settings with local defaults
```

## Prerequisites

- **Node 24** with corepack. Corepack provides the pinned pnpm version (`packageManager` in `package.json`).
- **Docker Desktop** (Windows: with the WSL 2 backend), running.
- **uv** (Python package and project manager). Windows, PowerShell:
  `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
- **Python 3.12**. uv installs it if needed: `uv python install 3.12`.
- **make** (optional, Python shortcuts only). On Windows, use the PowerShell commands below instead.

## Quickstart: Windows PowerShell

Run these from the repository root.

```powershell
# 1. Enable pnpm and install TypeScript dependencies
corepack enable
pnpm install

# 2. Install Python workspace dependencies and git hooks
uv sync --all-packages --group dev
uv run pre-commit install

# 3. Create local settings
Copy-Item .env.example .env

# 4. Start infrastructure (first start pulls images and creates volumes)
docker compose -f infra/docker/docker-compose.yml up -d

# 5. Apply database migrations (Prisma, owned by apps/backend)
pnpm db:migrate

# 6. Start the web app; this also starts the backend
pnpm nx serve web
```

Open http://localhost:4200. In a second terminal, start the internal AI service and, optionally, the worker:

```powershell
uv run uvicorn docqa_ai_api.main:app --reload --host 0.0.0.0 --port 8001
uv run docqa-worker
```

To run the AI service and worker as containers instead of on the host:

```powershell
docker compose -f infra/docker/docker-compose.yml --profile app up -d --build
```

To stop: `docker compose -f infra/docker/docker-compose.yml down`. To wipe all data (volumes, including the init scripts' databases), add `-v`.

## Quickstart: make (Python only)

Requires `make` (for example via Git Bash, WSL or Chocolatey on Windows). These targets cover the Python stack; use the pnpm commands above for the web and backend.

```bash
make setup      # uv sync + pre-commit install
make up         # start infrastructure
make ai-api     # internal AI service with reload on :8001
make worker     # ingestion worker
make help       # list every target
```

## Local service ports

| Service | URL / address | Notes |
|---------|---------------|-------|
| Web (dev) | http://localhost:4200 | `pnpm nx serve web`; proxies `/api` to the backend |
| Web (container) | http://localhost:8088 | nginx image (`--profile app`), proxies `/api` to the backend |
| Backend | http://localhost:3000 | Public API under `/api/v1`; health at `/healthz` and `/readyz` |
| ai-api | http://localhost:8001 | Internal; OpenAPI docs at `/docs` (not reachable from browsers in production) |
| Temporal UI | http://localhost:8080 | Workflow history |
| Temporal gRPC | localhost:7233 | Used by the worker |
| RustFS console | http://localhost:9001/rustfs/console/ | Login `rustfsadmin` / `rustfsadmin` (local only) |
| RustFS API | http://localhost:9000 | S3-compatible endpoint |
| Qdrant | http://localhost:6333 | Dashboard at `/dashboard` |
| Grafana | http://localhost:3002 | Traces, logs and metrics from `otel-lgtm`; moved from 3000 so it does not clash with the backend |
| Langfuse | http://localhost:3001 | LLM traces |
| Postgres | localhost:5432 | User and database `docqa` / `docqa` (local only) |
| Redis | localhost:6379 | |

## Real models and performance features

Out of the box every provider is a fake, so the whole stack runs with no models. To run with real local models, or to reproduce the benchmark numbers, do the one-time setup below.

### One-time setup (outside the repo)

1. **Docker memory.** Give Docker Desktop 11 GB (the stack plus a large index does not fit in the default). In `%UserProfile%\.wslconfig`:

   ```ini
   [wsl2]
   memory=11GB
   ```

   Then run `wsl --shutdown` and restart Docker Desktop.

2. **Ollama** (on the host, so it uses the GPU). Install Ollama for Windows, then pull the embedder and the two LLMs:

   ```powershell
   ollama pull nomic-embed-text
   ollama pull llama3.2:3b
   ollama pull qwen2.5:7b
   ```

   Containers reach it at `http://host.docker.internal:11434`; processes on the host use `http://localhost:11434`.

3. **Prompt-injection classifier (optional).** Download the ONNX export of [`protectai/deberta-v3-base-prompt-injection-v2`](https://huggingface.co/protectai/deberta-v3-base-prompt-injection-v2) (Apache-2.0) into `models/` at the repository root (git-ignored, mounted read-only at `/models` in the `ai-api` and `worker` containers):

   ```powershell
   uvx --from huggingface_hub hf download protectai/deberta-v3-base-prompt-injection-v2 --include "onnx/*" --local-dir models/prompt-injection
   ```

   The folder given as `model_dir` must contain `model.onnx`, `tokenizer.json` and `config.json` (here `models/prompt-injection/onnx`). Without it the classifier stays the fake (scores 0) and only the pattern rules screen questions and chunks.

### Configuration

Settings come from environment variables (`DOCQA_` prefix, nested with `__`, JSON for lists and objects), `.env`, or a YAML file named by `DOCQA_CONFIG_FILE` (see [config/docqa.example.yaml](config/docqa.example.yaml)). For the containers, put these in `.env`:

```dotenv
# Provider modules to load
DOCQA_PLUGINS=["docqa_core.providers.ollama","docqa_core.providers.onnx_classifier"]

# Embedder: nomic-embed-text, 768 dimensions
DOCQA_PROVIDERS__EMBEDDER__NAME=ollama
DOCQA_PROVIDERS__EMBEDDER__PARAMS={"model":"nomic-embed-text","dimension":768,"connection":{"base_url":"http://host.docker.internal:11434"}}

# LLM routing: short, simple questions to the 3B model, the rest to the 7B, with fallback
DOCQA_PROVIDERS__LLM__NAME=routed
DOCQA_PROVIDERS__LLM__PARAMS={"first_token_deadline_s":3,"routes":[{"name":"small","context_tokens":8192,"max_question_words":25,"simple_only":true,"provider":{"name":"ollama","params":{"model":"llama3.2:3b","connection":{"base_url":"http://host.docker.internal:11434"}}}},{"name":"large","context_tokens":32768,"provider":{"name":"ollama","params":{"model":"qwen2.5:7b","connection":{"base_url":"http://host.docker.internal:11434"}}}}]}

# Injection classifier (needs step 3 above)
DOCQA_PROVIDERS__CLASSIFIER__NAME=onnx
DOCQA_PROVIDERS__CLASSIFIER__PARAMS={"model_dir":"/models/prompt-injection/onnx"}
```

A single model instead of routing: `DOCQA_PROVIDERS__LLM__NAME=ollama` and `DOCQA_PROVIDERS__LLM__PARAMS={"model":"llama3.2:3b","connection":{"base_url":"http://host.docker.internal:11434"}}`. Changing the embedder model or dimension needs a re-index into a new collection.

### Serving models with vLLM

vLLM is the production model server (ADR 0003, [Discussion #206](https://github.com/AtulFalle/docQA/discussions/206)): it batches many people's questions on one GPU, where Ollama queues them. Ollama stays the laptop default; vLLM is opt-in.

Every model docQA runs, and where it can run:

| Model | Used for | On vLLM | Otherwise |
|---|---|---|---|
| Answer LLM (Qwen2.5 / Llama 3.2) | answers; also the rewrite of weak questions (G8 slow path), on the same server | `--profile vllm`, `providers.llm: vllm` (or a `routed` route) | Ollama, any OpenAI-compatible server |
| Embedder (`nomic-embed-text`) | chunk vectors at ingest, question vectors at query time | `--profile vllm-embed`, `providers.embedder: vllm` | Ollama |
| Reranker (cross-encoder, `BAAI/bge-reranker-v2-m3`) | reorders the hybrid-search candidates before the answer | `--profile vllm-rerank`, `providers.reranker: vllm` | the lexical `fake` reranker (word overlap) |
| Prompt-injection classifier (`deberta-v3-base-prompt-injection-v2`) | screening questions, rewritten questions and rule-matched chunks (G6) | no: vLLM does not run DeBERTa-v3 | ONNX Runtime on the CPU (`providers.classifier: onnx`), tens of ms per question |
| Question clean-up, injection rules, spelling (SymSpell) | sanitising the question before search (G6 L1/L2, G8) | not models: plain code in ai-api | always on |

**What it needs:** an NVIDIA GPU with compute capability 8.0 or newer (Ampere and later; the RTX 3050 Laptop qualifies), a recent driver, and Docker with GPU support (on Windows: Docker Desktop, WSL 2 backend, GPU support on). vLLM reserves its share of VRAM up front, so stop Ollama's models on the same GPU first (`ollama stop <model>`).

**Start it** (the first start downloads the weights and takes a few minutes; watch `docker compose logs -f vllm` until `Application startup complete`):

```powershell
docker compose -f infra/docker/docker-compose.yml --profile app --profile vllm up -d
```

Every setting is an environment variable in `.env`; the defaults fit the 4 GB laptop:

| Variable | Default (4 GB laptop) | A 12–24 GB GPU, for example |
|---|---|---|
| `VLLM_MODEL` | `Qwen/Qwen2.5-3B-Instruct-AWQ` | `Qwen/Qwen2.5-7B-Instruct-AWQ` |
| `VLLM_SERVED_NAME` | `qwen2.5-3b` | `qwen2.5-7b` |
| `VLLM_MAX_MODEL_LEN` | `4096` | `16384` |
| `VLLM_GPU_MEMORY_UTILIZATION` | `0.85` | `0.90` (`0.75` if `vllm-embed` shares the card) |
| `VLLM_MAX_NUM_SEQS` | `8` | `64` |
| `VLLM_EXTRA_ARGS` | empty | any `vllm serve` flag, e.g. `--enforce-eager` if the laptop runs out of memory at start |
| `VLLM_API_KEY` | `docqa-local-vllm` | a real secret when the port is reachable from other machines |

**Try all three on a 4 GB laptop GPU** with small models (Qwen2.5-0.5B, nomic-embed, an ms-marco MiniLM reranker from `infra/docker/vllm-small.env`), then smoke-check them. They need about 3 GB free on the card (`nvidia-smi`): run `ollama stop` on loaded models and close GPU-heavy apps first. If vLLM reports `No available memory for the cache blocks`, raise that server's share or lower its `MAX_MODEL_LEN`.

```bash
make up-vllm        # starts vllm, vllm-embed, vllm-rerank one after another, waits for each to be healthy
make verify-vllm    # health, chat, cache_salt, stream, 8 questions at once, embeddings, rerank, /metrics
make down-vllm
```

Without `make` (PowerShell), run the same steps by hand:

```powershell
$c = "docker compose -f infra/docker/docker-compose.yml --env-file infra/docker/vllm-small.env --profile vllm --profile vllm-embed --profile vllm-rerank"
foreach ($s in "vllm","vllm-embed","vllm-rerank") { Invoke-Expression "$c up -d --wait $s" }
uv run python -I infra/scripts/verify_vllm.py
```

**Point docQA at it** in `.env` (the `vllm` provider asks the server which model it serves, and salts every request with the tenant so the prompt cache is never shared across tenants):

```dotenv
DOCQA_PLUGINS=["docqa_core.providers.vllm","docqa_core.providers.ollama","docqa_core.providers.onnx_classifier"]
# One model on vLLM:
DOCQA_PROVIDERS__LLM__NAME=vllm
DOCQA_PROVIDERS__LLM__PARAMS={"connection":{"base_url":"http://vllm:8000/v1","api_key":"docqa-local-vllm","max_concurrency":32}}
```

Or keep routing, with the small model on vLLM and the large one on Ollama (the laptop cannot hold both in vLLM):

```dotenv
DOCQA_PROVIDERS__LLM__NAME=routed
DOCQA_PROVIDERS__LLM__PARAMS={"first_token_deadline_s":3,"routes":[{"name":"small","context_tokens":4096,"max_question_words":25,"simple_only":true,"provider":{"name":"vllm","params":{"connection":{"base_url":"http://vllm:8000/v1","api_key":"docqa-local-vllm","max_concurrency":32}}}},{"name":"large","context_tokens":32768,"provider":{"name":"ollama","params":{"model":"qwen2.5:7b","connection":{"base_url":"http://host.docker.internal:11434"}}}}]}
```

Set `context_tokens` of a vLLM route to its `VLLM_MAX_MODEL_LEN`. Then `docker compose ... up -d ai-api` to reload, and ask a question: Grafana's **docQA · Answering → Model servers: vLLM** row shows requests running and waiting per server, the LLM's TTFT and queue time, tokens per second, KV cache use, the prefix-cache hit rate, preemptions, and the embedder and reranker latency. Grafana alerts (folder **docQA**, group `model-servers`) fire when requests wait more than 5 s at p95 for a minute, the KV cache stays above 95 %, requests are preempted, or the reranker fails and answers fall back to search order. They have no contact point yet, so they show under **Alerting → Alert rules**.

**On a separate GPU machine** (a cloud VM, for example): copy `infra/docker/docker-compose.yml` there and run only `docker compose -f docker-compose.yml --profile vllm up -d vllm` with a strong `VLLM_API_KEY`. On the laptop, use `"base_url":"http://<gpu-host>:8010/v1"` and that key, and add `'<gpu-host>:8010'` to the `vllm` job in `infra/prometheus/prometheus.yaml` for the dashboard. Prefer an SSH tunnel (`ssh -L 8010:localhost:8010 <gpu-host>`, then `http://host.docker.internal:8010/v1`) to opening the port. Send it only the sample or synthetic corpus: ADR 0004 keeps real documents on our own infrastructure.

**Embeddings on vLLM too** (GPUs with room to spare, not the 4 GB laptop): add `--profile vllm-embed` (serves `nomic-ai/nomic-embed-text-v1.5` on port 8011), then `DOCQA_PROVIDERS__EMBEDDER__NAME=vllm` and `DOCQA_PROVIDERS__EMBEDDER__PARAMS={"model":"nomic-embed-text","dimension":768,"document_prefix":"search_document: ","query_prefix":"search_query: ","document_priority":10,"connection":{"base_url":"http://vllm-embed:8000/v1","api_key":"docqa-local-vllm"}}`. A different embedding server gives slightly different vectors, so re-index after switching. `vllm-embed` runs with `--scheduling-policy priority`, and `document_priority` puts ingest batches behind question embeddings, so a big upload does not slow questions down; drop the flag and the parameter together.

**Reranker on vLLM** (replaces the word-overlap reranker with a real cross-encoder): add `--profile vllm-rerank` (serves `BAAI/bge-reranker-v2-m3` on port 8012; set `VLLM_RERANK_MODEL` to `BAAI/bge-reranker-base` for a smaller one), then `DOCQA_PROVIDERS__RERANKER__NAME=vllm` and `DOCQA_PROVIDERS__RERANKER__PARAMS={"connection":{"base_url":"http://vllm-rerank:8000/v1","api_key":"docqa-local-vllm"}}`. All candidates go in one `/v1/rerank` call; chunks are cut to `max_document_chars` (4000). Scores become 0–1 relevance, so re-check `DOCQA_ANSWERING__MIN_SCORE` (abstain below it) and `DOCQA_ANSWERING__WEAK_SCORE` against the eval set after switching.

**Sharing one GPU.** Each vLLM server reserves `*_GPU_MEMORY_UTILIZATION` of the card's memory, and the shares must add up to less than 1. On the 4 GB laptop run one server at a time (the LLM at `0.85`, or the embedder and reranker together at `0.15` + `0.25` with the LLM on Ollama). On a 12 GB card all three fit, for example LLM `0.60`, embedder `0.10`, reranker `0.20`, with the 3B model or the 7B AWQ model at `VLLM_MAX_MODEL_LEN=8192`.

### What each feature does and how to switch it

| Feature | Goal | Setting (default) | Notes |
|---|---|---|---|
| Hybrid search: dense vectors + BM25 keywords fused in Qdrant, ACL filter before retrieval | G2, G3 | `DOCQA_RETRIEVAL__MODE` (`memory`; `hybrid` in compose) | `memory` uses the fake in-memory store |
| int8 scalar quantization of dense vectors (RAM), full vectors on disk | G2.1 | always on | existing collections convert once, in place |
| Query-embedding and answer cache (Redis), keyed by access, question, model and content revision | G4 | `DOCQA_CACHE__ENABLED` (`false`; `true` in compose), `DOCQA_CACHE__ANSWER_TTL_S` (3600) | never served across users with different access or after an upload, delete or access change |
| Spelling correction (SymSpell on tenant vocabulary + dictionary) | G8 fast path | `DOCQA_RETRIEVAL__SPELLING` (`true`) | hybrid mode only; corrections are never shown |
| LLM rewrite when retrieval is weak, then one more search | G8 slow path | `DOCQA_ANSWERING__REWRITE_WEAK` (`false`; `true` in compose), `DOCQA_ANSWERING__WEAK_SCORE` (0.5) | counted in `docqa_retrieval_path_total` |
| LLM routing with fallback and first-token deadline | G5 | `DOCQA_PROVIDERS__LLM__NAME=routed` (see above) | counted in `docqa_llm_routed_total` by route and outcome |
| Context budget: lowest-ranked sources dropped to fit the window | G5.2 | `DOCQA_ANSWERING__CONTEXT_TOKENS` (8192), `DOCQA_ANSWERING__MAX_OUTPUT_TOKENS` (512) | with `routed`, the smaller of this and the largest route |
| Question screening: L1 clean, L2 rules + classifier; high risk refused, medium logged | G6 | always on; classifier via `DOCQA_PROVIDERS__CLASSIFIER__*` | |
| Document screening at ingest: rules, hidden text, classifier on rule-matched chunks; risky chunks flagged and never retrieved | G6 | `DOCQA_INGEST__SCREEN_CHUNKS` (`true`) | off only to measure its cost |
| Hardened prompts and output checks (random source delimiters, links stripped, abstain on system-prompt echo) | G6 | always on | |
| Concurrent embedding batches | G1, G2 | `max_concurrency` in the embedder's `connection` (4) | |
| vLLM model servers for the LLM, embedder and reranker: continuous batching, per-tenant prefix cache (`cache_salt`), served model checked at first use | Discussion #206 | profiles `vllm`, `vllm-embed`, `vllm-rerank` and the `vllm` providers (see above) | Ollama stays the laptop default; the injection classifier stays on ONNX |

### Benchmarks

`docqa-bench` measures every goal of Discussion #179 against the running stack: `large-docs`, `crash-recovery`, `big-upload`, `many-docs`, `fairness`, `query-latency`, `cache`, `routing`, `security` and `spelling`. Results go to Postgres (`bench.runs`, `bench.results`) and appear on the Grafana **Goal board** (http://localhost:3002), which also shows the latest result of every goal. Before benchmarking, set `QUERY_RATE_LIMIT_PER_MINUTE=100000` in `.env`.

```powershell
uv run docqa-bench --label local --models fake query-latency
```

How to run each scenario, which goals need two runs, and how to read the results: [docs/testing-and-benchmarks.md](docs/testing-and-benchmarks.md).

## Running tests

TypeScript (Nx, pnpm):

```powershell
pnpm nx affected -t lint typecheck test build   # lint, types, unit tests, builds for changed projects
pnpm format:check                                # Prettier
pnpm nx e2e web-e2e                              # Playwright, API mocked
pnpm nx e2e backend-e2e                          # needs the backend and infrastructure running
```

Python (uv):

```powershell
uv run pytest -m "not integration"   # unit tests, no infrastructure needed
uv run pytest                        # everything; needs the infrastructure running
uv run ruff check .
uv run ruff format --check .
uv run mypy libs/py-core/src services/ai-api/src services/ingestion-worker/src eval/src
```

Integration tests need `DOCQA_TEST_DATABASE_URL` (see `.env.example`). The database must already be migrated by Prisma (`pnpm db:migrate`); the Python mirror is checked by `test_core_schema_contract.py`. Schema drift is checked with `pnpm db:drift`.

## Evaluation

The golden dataset lives in `eval/datasets/golden_v0.jsonl` and is checked against the sample corpus in `eval/corpus/sample/`:

```powershell
uv run docqa-eval validate eval/datasets/golden_v0.jsonl --corpus eval/corpus/sample
uv run docqa-eval stats eval/datasets/golden_v0.jsonl
```

Performance benchmarks (`docqa-bench`) are described under [Benchmarks](#benchmarks).

## CI/CD

- **CI** (`.github/workflows/ci.yml`) runs on every pull request and on pushes to `main`: Ruff lint and format, mypy, Python tests with coverage against a Postgres service, eval dataset validation, Docker image builds, and compose file validation. The TypeScript jobs (`CI / js`, `CI / e2e-web`, and Prisma migrate and drift in `CI / test`) are the target state and land with the apps. Details: [docs/engineering/ci-cd.md](docs/engineering/ci-cd.md).
- **CD** (`.github/workflows/cd.yml`) runs on pushes to `main` and `v*` tags: builds the `ai-api` and `ingestion-worker` images and pushes them to GitHub Container Registry (`ghcr.io/<owner>/docqa-ai-api`, `docqa-workers`). The `deploy` step is a placeholder until ADR 0002 is accepted.
- **Dependabot** checks GitHub Actions, Python dependencies and Docker base images weekly.

## Code quality

Ruff, strict mypy, import-linter boundaries, a coverage ratchet and security scanning gate every Python change; Prettier, ESLint (including Nx module boundaries), strict TypeScript and the web and backend tests gate TypeScript changes once their CI jobs land. The rules, the gate table and the Definition of Done are in [docs/engineering/](docs/engineering/README.md). The enforced settings live in `eslint.config.mjs`, `tsconfig.base.json`, `.prettierrc` and `pyproject.toml`.

## Documentation

- [CONTRIBUTING.md](CONTRIBUTING.md): branching, commit style, local setup, PR checklist
- [docs/testing-and-benchmarks.md](docs/testing-and-benchmarks.md): how to test, run the benchmarks and read the results
- [docs/engineering/](docs/engineering/README.md): engineering standards for TypeScript, Angular, NestJS and Python
- [docs/adr/](docs/adr/): architecture decision records, including open decisions (deployment, LLM provider, data residency)
- [docs/milestones/M0.md](docs/milestones/M0.md): M0 checklist mapped to files
- [architecture/production-rag-plan-v1.md](architecture/production-rag-plan-v1.md): architecture plan
