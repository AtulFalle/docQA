-- ai-api's answer cache keys on each tenant's latest documents.updated_at (Discussion #179,
-- G4); this index makes that lookup index-only.
CREATE INDEX "ix_documents_tenant_id_updated_at" ON "documents"("tenant_id", "updated_at");
