"""Typed runtime configuration for all docQA services.

Sources, highest priority first:

1. Arguments passed to ``Settings(...)`` (tests).
2. Environment variables with the ``DOCQA_`` prefix. Nested fields use ``__``, for example
   ``DOCQA_PROVIDERS__LLM__NAME=fake``. Flat variables such as ``DOCQA_DATABASE_URL`` work as
   before.
3. The ``.env`` file.
4. The YAML file named by ``DOCQA_CONFIG_FILE``, if set, with ``${ENV}`` interpolation
   (see ``yaml_file.py``).
5. The defaults below.
"""

import os
from functools import lru_cache
from pathlib import Path
from tempfile import gettempdir
from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    ValidationError,
    model_validator,
)
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from docqa_core.config.yaml_file import load_yaml_config
from docqa_core.domain.errors import ConfigError

CONFIG_FILE_ENV = "DOCQA_CONFIG_FILE"


class ProviderSettings(BaseModel):
    """Which implementation backs one interface, and the parameters it is built with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(default="fake", min_length=1)
    params: dict[str, JsonValue] = Field(default_factory=dict)


class ProvidersSettings(BaseModel):
    """Provider choice per interface. Every interface defaults to its fake implementation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    llm: ProviderSettings = Field(default_factory=ProviderSettings)
    embedder: ProviderSettings = Field(default_factory=ProviderSettings)
    vector_store: ProviderSettings = Field(default_factory=ProviderSettings)
    reranker: ProviderSettings = Field(default_factory=ProviderSettings)
    parser: ProviderSettings = Field(default_factory=ProviderSettings)
    chunker: ProviderSettings = Field(default_factory=ProviderSettings)
    classifier: ProviderSettings = Field(default_factory=ProviderSettings)


class AnsweringSettings(BaseModel):
    """How many candidates to retrieve, how many to answer from, and when to abstain.

    ``context_tokens``: the model's context window; the lowest-ranked sources are dropped until
    the prompt and ``max_output_tokens`` fit it (G5.2). With the ``routed`` LLM the smaller of
    this and its largest route is used. ``rewrite_weak``: when no source scores at least
    ``weak_score``, the LLM rewrites the question once and retrieval runs again (G8 slow path).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidates: int = Field(default=50, ge=1, le=200)
    top_k: int = Field(default=5, ge=1, le=20)
    min_score: float = Field(default=0.3, ge=0.0, le=1.0)
    max_output_tokens: int = Field(default=512, ge=16, le=8192)
    context_tokens: int = Field(default=8192, ge=512, le=1_048_576)
    rewrite_weak: bool = False
    weak_score: float = Field(default=0.5, ge=0.0, le=1.0)


class RetrievalSettings(BaseModel):
    """Where ai-api searches (Discussion #164, PR 6).

    ``memory``: the configured ``vector_store`` provider, the fake in tests and with
    ``dev_corpus_dir``. ``hybrid``: dense and BM25 keyword search in Qdrant over what the worker
    ingested, fused with reciprocal rank fusion inside Qdrant, with the ACL pre-filter
    (Discussion #179). ``spelling``: in hybrid mode, correct question typos before searching
    (G8); off only to measure the baseline.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["memory", "hybrid"] = "memory"
    spelling: bool = True


class CacheSettings(BaseModel):
    """Redis caches for questions (Discussion #179, G4); hybrid retrieval only.

    Query embeddings are keyed by model and text. Answers are keyed by tenant, the asker's
    principal set, the question, the model and prompt, and the tenant's content revision (the
    latest ``documents.updated_at``), so an upload, delete or access change is never answered
    from the cache.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    answer_ttl_s: int = Field(default=3600, ge=1, le=7 * 86400)
    embedding_ttl_s: int = Field(default=86400, ge=1, le=30 * 86400)


class DispatcherSettings(BaseModel):
    """How the worker admits queued jobs (``admit_jobs()``, ADR 0006 6D) and starts workflows."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = True
    # Running jobs per tenant unless tenant_settings.max_running_jobs says otherwise.
    per_tenant_running: int = Field(default=3, ge=1, le=1000)
    # Running jobs across all tenants.
    global_running: int = Field(default=20, ge=1, le=10_000)
    poll_interval_s: float = Field(default=0.5, gt=0, le=60)


class IngestSettings(BaseModel):
    """How the worker ingests a document version (ADR 0006 §6 and §8)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Pages per batch: each batch is read, chunked, embedded and stored, then progress is saved.
    batch_pages: int = Field(default=50, ge=1, le=1000)
    # Deployment defaults; tenant_settings may set lower values.
    max_pages: int = Field(default=5000, ge=1, le=10_000)
    max_chunks: int = Field(default=100_000, ge=1, le=200_000)
    # Where the worker keeps a local copy of the file while it is ingested.
    cache_dir: Path = Path(gettempdir()) / "docqa-ingest"
    # Collection name prefix in Qdrant; the rest is derived from the embedder.
    collection_prefix: str = Field(default="chunks", pattern=r"^[a-z][a-z0-9_]{0,30}$")
    # Screen every chunk for prompt injection (Discussion #179, G6 L3). Off only to measure
    # its cost (DOCQA_INGEST__SCREEN_CHUNKS=false).
    screen_chunks: bool = True


class LangfuseSettings(BaseModel):
    """Where ai-api sends LLM traces, and whether prompts and answers go with them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    host: str = "http://localhost:3001"
    public_key: str = ""
    secret_key: SecretStr = SecretStr("")
    # Send the question, prompt and answer text. Off by default; local only (see Settings).
    capture_content: bool = False
    batch_size: int = Field(default=50, ge=1, le=1000)
    flush_interval_s: float = Field(default=2.0, gt=0, le=60)
    max_queue: int = Field(default=10_000, ge=1, le=1_000_000)
    timeout_s: float = Field(default=5.0, gt=0, le=60)

    @model_validator(mode="after")
    def _keys_when_enabled(self) -> Self:
        if self.enabled and not (self.public_key and self.secret_key.get_secret_value()):
            raise ValueError("langfuse.enabled needs public_key and secret_key")
        return self


class Settings(BaseSettings):
    """Typed runtime configuration for all docQA services."""

    model_config = SettingsConfigDict(
        env_prefix="DOCQA_", env_file=".env", env_nested_delimiter="__", extra="ignore"
    )

    env: Literal["local", "dev", "staging", "prod"] = "local"
    service_name: str = "docqa"
    log_level: str = "INFO"
    log_json: bool = True
    database_url: str = "postgresql+psycopg://docqa:docqa@localhost:5432/docqa"
    redis_url: str = "redis://localhost:6379/0"
    qdrant_url: str = "http://localhost:6333"
    s3_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "rustfsadmin"
    s3_secret_key: SecretStr = SecretStr("rustfsadmin")
    s3_bucket_raw: str = "docqa-raw"
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    temporal_task_queue: str = "ingestion"
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = "http://localhost:4317"
    plugins: list[str] = Field(default_factory=list)
    providers: ProvidersSettings = Field(default_factory=ProvidersSettings)
    answering: AnsweringSettings = Field(default_factory=AnsweringSettings)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    langfuse: LangfuseSettings = Field(default_factory=LangfuseSettings)
    dispatcher: DispatcherSettings = Field(default_factory=DispatcherSettings)
    ingest: IngestSettings = Field(default_factory=IngestSettings)
    # How ai-api learns who is asking. "signed_token" (PR-804) is the default and, until it
    # exists, rejects every query: fail closed. "dev_headers" trusts plain X-Docqa-* headers and
    # is refused outside env=local.
    internal_auth: Literal["signed_token", "dev_headers"] = "signed_token"
    # Local only: index this Markdown corpus (with its manifest.json) into the fake stack at
    # startup, for example eval/corpus/sample.
    dev_corpus_dir: Path | None = None

    @model_validator(mode="after")
    def _cache_needs_hybrid_retrieval(self) -> Self:
        if self.cache.enabled and self.retrieval.mode != "hybrid":
            raise ValueError("cache.enabled needs retrieval.mode=hybrid")
        return self

    @model_validator(mode="after")
    def _dev_corpus_needs_memory_retrieval(self) -> Self:
        if self.dev_corpus_dir is not None and self.retrieval.mode != "memory":
            raise ValueError("dev_corpus_dir loads the in-memory store; use retrieval.mode=memory")
        return self

    @model_validator(mode="after")
    def _dev_features_are_local_only(self) -> Self:
        if self.env == "local":
            return self
        if self.internal_auth == "dev_headers":
            raise ValueError("internal_auth=dev_headers is only allowed when env=local")
        if self.dev_corpus_dir is not None:
            raise ValueError("dev_corpus_dir is only allowed when env=local")
        if self.langfuse.capture_content:
            raise ValueError("langfuse.capture_content is only allowed when env=local")
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Add the YAML file below the environment and ``.env``, above the defaults."""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSource(settings_cls),
            file_secret_settings,
        )


class YamlConfigSource(PydanticBaseSettingsSource):
    """Settings from the YAML file named by ``DOCQA_CONFIG_FILE``, if that variable is set."""

    def __init__(self, settings_cls: type[BaseSettings], path: Path | None = None) -> None:
        """Read from ``path``, or from ``DOCQA_CONFIG_FILE`` when no path is given."""
        super().__init__(settings_cls)
        configured = os.environ.get(CONFIG_FILE_ENV)
        self._path = path if path is not None else (Path(configured) if configured else None)

    def get_field_value(
        self,
        field: FieldInfo,  # noqa: ARG002  # required by the base class signature
        field_name: str,
    ) -> tuple[Any, str, bool]:
        """Unused: the whole file is returned at once by ``__call__``."""
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        """Return the file's settings, rejecting top-level keys that are not settings.

        Raises:
            ConfigError: If the file cannot be loaded or has an unknown top-level key.
        """
        if self._path is None:
            return {}
        data = load_yaml_config(self._path, os.environ)
        fields = set(self.settings_cls.model_fields)
        unknown = sorted(set(data) - fields)
        if unknown:
            raise ConfigError(
                f"config file {self._path} has unknown setting(s): {', '.join(unknown)}"
            )
        return data


def describe_validation_error(error: ValidationError) -> str:
    """Return one readable line per invalid field. Input values are left out (secrets)."""
    lines = [
        f"  {'.'.join(str(part) for part in item['loc']) or '(root)'}: {item['msg']}"
        for item in error.errors()
    ]
    return "invalid configuration:\n" + "\n".join(lines)


@lru_cache
def get_settings() -> Settings:
    """Return the cached process-wide settings.

    Raises:
        ConfigError: If any source holds an invalid value. The message lists every problem.
    """
    try:
        return Settings()
    except ValidationError as exc:
        raise ConfigError(describe_validation_error(exc)) from exc
