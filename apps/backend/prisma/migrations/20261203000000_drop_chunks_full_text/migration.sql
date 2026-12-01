-- Keyword search moved from Postgres full text to BM25 sparse vectors in Qdrant (Discussion
-- #179): ranking every OR match took over 5 s at 84k chunks. The GIN index is no longer read,
-- and maintaining it slowed every chunk insert during ingestion, so it goes.
DROP INDEX IF EXISTS "ix_chunks_text_fts";
