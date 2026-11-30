import { type Id, type IsoDateTime } from '../common/primitives.models';
import { type UploadStatus, type VersionStatus } from './document.models';

/** MIME types accepted at upload in this release. Tenants may narrow the list further. */
export const UPLOAD_MIME_TYPES = ['application/pdf', 'text/plain', 'text/markdown'] as const;
export type UploadMimeType = (typeof UPLOAD_MIME_TYPES)[number];

/** Who can read the document once it is ready. The uploader always gets an admin grant. */
export const UPLOAD_VISIBILITIES = ['private', 'tenant'] as const;
export type UploadVisibility = (typeof UPLOAD_VISIBILITIES)[number];

/**
 * `POST /api/v1/uploads`: start a presigned multipart upload. Limits, quota and the duplicate
 * rule (409) are checked here, before any bytes move.
 */
export interface StartUploadRequest {
    /** File name as the user chose it; becomes the document title. */
    filename: string;
    /** Exact size in bytes. Checked against the stored object at completion. */
    sizeBytes: number;
    mimeType: UploadMimeType;
    /** Lowercase hex SHA-256 of the whole file, computed in the browser while reading it. */
    sha256: string;
}

/** `POST /api/v1/uploads/{id}/complete`, sent once every part is uploaded. */
export interface CompleteUploadRequest {
    /** Defaults to `private`. */
    visibility?: UploadVisibility;
}

/** A presigned URL for one part. PUT the part's bytes to it as-is. */
export interface UploadPartUrl {
    /** 1-based part number. */
    partNumber: number;
    url: string;
}

/** The parts the client still has to send, with fresh presigned URLs. */
export interface UploadPlan {
    uploadId: Id;
    status: UploadStatus;
    /** Every part is this size except the last. */
    partSizeBytes: number;
    partCount: number;
    /** Parts the storage already holds; a resumed upload skips them. */
    uploadedParts: number[];
    /** URLs for the parts not uploaded yet. Each expires at `urlsExpireAt`. */
    partUrls: UploadPartUrl[];
    urlsExpireAt: IsoDateTime;
    /** After this the upload is abandoned and its parts are deleted. */
    expiresAt: IsoDateTime;
}

/** `POST /api/v1/uploads/{id}/complete`: the document, version and ingest job it created. */
export interface CompleteUploadResponse {
    documentId: Id;
    documentVersionId: Id;
    jobId: Id;
    status: VersionStatus;
}
