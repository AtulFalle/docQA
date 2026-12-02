-- Spelling correction (Discussion #179, G8): each tenant's vocabulary, the words of its chunks
-- and how many chunks hold each. The worker adds every batch's words at ingest; ai-api loads a
-- tenant's terms to correct question typos towards them. Terms are never shown to users, and a
-- deleted document's words stay (harmless: they only steer internal search).

-- CreateTable
CREATE TABLE "tenant_terms" (
    "tenant_id" UUID NOT NULL,
    "term" VARCHAR(40) NOT NULL,
    "frequency" INTEGER NOT NULL DEFAULT 0,

    CONSTRAINT "pk_tenant_terms" PRIMARY KEY ("tenant_id","term")
);

-- AddForeignKey
ALTER TABLE "tenant_terms" ADD CONSTRAINT "fk_tenant_terms_tenant_id_tenants" FOREIGN KEY ("tenant_id") REFERENCES "tenants"("id") ON DELETE CASCADE ON UPDATE CASCADE;

-- Row-level security, as on every tenant table.
ALTER TABLE "tenant_terms" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "tenant_terms" FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON "tenant_terms"
    USING (tenant_id = app_current_tenant())
    WITH CHECK (tenant_id = app_current_tenant());

GRANT SELECT, INSERT, UPDATE ON "tenant_terms" TO docqa_worker;
GRANT SELECT ON "tenant_terms" TO docqa_ai;
