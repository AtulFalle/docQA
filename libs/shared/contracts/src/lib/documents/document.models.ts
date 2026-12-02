import { type Id, type IsoDateTime } from '../common/primitives.models';
import { type PageQuery } from '../common/pagination.models';
import { type JobProgress } from '../jobs/job.models';

/**
 * Document lifecycle (documents.status). Ingestion state lives on the versions; the status
 * shown to users is derived from the current or newest version. Mirrors DocumentStatus in
 * docqa_core and the CHECK constraint.
 */
export const DOCUMENT_STATUSES = ['active', 'deleting'] as const;
export type DocumentStatus = (typeof DOCUMENT_STATUSES)[number];

/** Ingestion state of one document version. Mirrors VersionStatus in docqa_core. */
export const VERSION_STATUSES = [
    'pending',
    'scanning',
    'processing',
    'ready',
    'failed',
    'rejected',
] as const;
export type VersionStatus = (typeof VERSION_STATUSES)[number];

/** Why a version was rejected. Rejections are never retried. Mirrors RejectionReason. */
export const REJECTION_REASONS = [
    'too_large',
    'too_many_pages',
    'too_many_chunks',
    'unsupported_type',
    'encrypted',
    'infected',
    'duplicate',
    'hash_mismatch',
    'quota_exceeded',
] as const;
export type RejectionReason = (typeof REJECTION_REASONS)[number];

/** State of a presigned multipart upload. Mirrors UploadStatus in docqa_core. */
export const UPLOAD_STATUSES = ['initiated', 'completed', 'aborted', 'expired'] as const;
export type UploadStatus = (typeof UPLOAD_STATUSES)[number];

/** One document in `GET /api/v1/documents`, newest first. */
export interface DocumentSummary {
    id: Id;
    title: string;
    /** Status of the newest version: what the user sees. */
    status: VersionStatus;
    rejectionReason?: RejectionReason;
    sizeBytes: number;
    mimeType?: string;
    pageCount?: number;
    createdAt: IsoDateTime;
    /** The newest version's ingest job, while it exists. */
    job?: JobProgress;
    /** True when you may change who can access it (tenant admin, or an `admin` grant). */
    canManageAccess?: boolean;
    /** Share (0-1) of the newest version's chunks excluded from answers as likely prompt injection. Sent only to those who may manage the document, and only when above 0. */
    injectionRiskScore?: number;
}

/** `GET /api/v1/documents` query. */
export type DocumentListQuery = PageQuery;

/** `GET /api/v1/documents` response: a `Page<DocumentSummary>`, spelled out for the OpenAPI generator. */
export interface DocumentPage {
    items: DocumentSummary[];
    /** Absent on the last page. */
    nextCursor?: string;
}
