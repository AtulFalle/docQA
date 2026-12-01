-- Keyword half of hybrid retrieval (Discussion #164, PR 6).
--
-- ai-api searches chunk text with websearch_to_tsquery('english', ...) against this expression
-- and fuses the result with the Qdrant vector search. The query must use the same expression,
-- to_tsvector('english', text), or Postgres cannot use the index.
--
-- An expression index is outside what Prisma models, so it does not show up as schema drift.
CREATE INDEX "ix_chunks_text_fts" ON "chunks" USING gin (to_tsvector('english', "text"));
