"""Store an answer, its citations and its usage for a query the backend created.

ADR 0006 §4.2: the backend inserts the ``queries`` row; ai-api writes ``answers``, ``citations``
and ``usage_events``. Everything runs in one transaction with the RLS tenant set, so rows land
in the principal's tenant only. A query of another tenant is invisible (RLS) and a query of
another user is refused, both as ``NotFoundError``.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from docqa_core.db import make_sessionmaker, set_tenant_context
from docqa_core.domain.access import Principal
from docqa_core.domain.answers import Answer
from docqa_core.domain.errors import NotFoundError
from docqa_core.value_sets import QuerySource

NO_PROVIDER = "none"

_QUERY_OWNER = text("SELECT user_id FROM queries WHERE id = :q")
_INSERT_ANSWER = text(
    "INSERT INTO answers (tenant_id, query_id, text, provider, model, prompt_version)"
    " VALUES (:t, :q, :text, :provider, :model, :prompt) RETURNING id"
)
_INSERT_CITATION = text(
    "INSERT INTO citations (tenant_id, answer_id, ordinal, chunk_id, document_id,"
    " document_version_id, page_start, page_end, quote, score)"
    " VALUES (:t, :a, :ordinal, :chunk, :doc, :version, :page_start, :page_end, :quote, :score)"
)
_INSERT_USAGE = text(
    "INSERT INTO usage_events (tenant_id, kind, source, provider, model, input_tokens,"
    " output_tokens, units, request_id, user_id, query_id)"
    " VALUES (:t, :kind, :source, :provider, :model, :input, :output, :units, :request, :user,"
    " :q)"
)


@dataclass(frozen=True, slots=True)
class AnswerStore:
    """Writes answers through the ai-api database connection."""

    engine: AsyncEngine

    async def save(
        self, answer: Answer, *, principal: Principal, query_id: UUID, request_id: str | None
    ) -> UUID:
        """Store ``answer`` for ``query_id`` and return the new answer id.

        Raises:
            NotFoundError: If the query does not exist in the principal's tenant, or belongs to
                another user.
        """
        sessions = make_sessionmaker(self.engine)
        async with sessions() as session, session.begin():
            await set_tenant_context(
                session, principal.tenant_id, user_id=principal.user_id, request_id=request_id
            )
            result = await session.execute(_QUERY_OWNER, {"q": query_id})
            owner: object = result.scalar_one_or_none()
            if not isinstance(owner, UUID) or owner != principal.user_id:
                raise NotFoundError("query not found")
            answer_id = await self._insert_answer(session, answer, principal, query_id)
            await self._insert_citations(session, answer, principal, answer_id)
            await self._insert_usage(session, answer, principal, query_id, request_id)
        return answer_id

    async def _insert_answer(
        self, session: AsyncSession, answer: Answer, principal: Principal, query_id: UUID
    ) -> UUID:
        provider = answer.usage[0].provider if answer.usage else NO_PROVIDER
        row = await session.execute(
            _INSERT_ANSWER,
            {
                "t": principal.tenant_id,
                "q": query_id,
                "text": answer.text,
                "provider": provider,
                "model": answer.model,
                "prompt": answer.prompt_version,
            },
        )
        return UUID(str(row.scalar_one()))

    async def _insert_citations(
        self, session: AsyncSession, answer: Answer, principal: Principal, answer_id: UUID
    ) -> None:
        if not answer.citations:
            return
        await session.execute(
            _INSERT_CITATION,
            [
                {
                    "t": principal.tenant_id,
                    "a": answer_id,
                    "ordinal": citation.ordinal,
                    "chunk": citation.chunk_id,
                    "doc": citation.document_id,
                    "version": citation.document_version_id,
                    "page_start": citation.page_start,
                    "page_end": citation.page_end,
                    "quote": citation.quote or "",
                    "score": citation.score,
                }
                for citation in answer.citations
            ],
        )

    async def _insert_usage(
        self,
        session: AsyncSession,
        answer: Answer,
        principal: Principal,
        query_id: UUID,
        request_id: str | None,
    ) -> None:
        if not answer.usage:
            return
        await session.execute(
            _INSERT_USAGE,
            [
                {
                    "t": principal.tenant_id,
                    "kind": usage.kind.value,
                    "source": QuerySource.USER.value,
                    "provider": usage.provider,
                    "model": usage.model,
                    "input": usage.input_tokens,
                    "output": usage.output_tokens,
                    "units": usage.units,
                    "request": request_id,
                    "user": principal.user_id,
                    "q": query_id,
                }
                for usage in answer.usage
            ],
        )
