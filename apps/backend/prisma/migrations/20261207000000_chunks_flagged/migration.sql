-- Ingest screening (Discussion #179, G6 L3): chunks rated high injection risk are kept but
-- never retrieved. document_versions.injection_risk_score holds the share of flagged chunks.
ALTER TABLE "chunks" ADD COLUMN "flagged" BOOLEAN NOT NULL DEFAULT false;
