import {
    ConflictException,
    HttpException,
    HttpStatus,
    PayloadTooLargeException,
    UnprocessableEntityException,
    UnsupportedMediaTypeException,
} from '@nestjs/common';
import { type StartUploadRequest, UPLOAD_MIME_TYPES } from '@docqa/contracts';

const GIB = 1024 ** 3;
/** Part size for multipart uploads (ADR 0006): 16 MiB, so 1 GiB is 64 parts. */
export const PART_SIZE_BYTES = 16 * 1024 ** 2;
/** Deployment ceiling; no tenant can go above it. */
export const MAX_FILE_BYTES_CEILING = GIB;
/** How long a part URL stays valid. */
export const PART_URL_TTL_SECONDS = 15 * 60;
/** An upload not completed in this time is abandoned. */
export const UPLOAD_TTL_MS = 24 * 60 * 60 * 1000;

/** Upload limits for one tenant: ADR 0006 §6 defaults, narrowed by `tenant_settings`. */
export interface UploadLimits {
    maxFileBytes: number;
    maxStorageBytes: number;
    maxDocuments: number;
    maxConcurrentUploadsPerUser: number;
    maxConcurrentUploads: number;
    maxQueuedJobs: number;
    allowedMimeTypes: readonly string[];
}

/** The `tenant_settings` columns the limits read; null means "use the default". */
export interface TenantLimitSettings {
    maxFileBytes: bigint | null;
    maxStorageBytes: bigint | null;
    maxDocuments: number | null;
    maxConcurrentUploadsPerUser: number | null;
    maxConcurrentUploads: number | null;
    maxQueuedJobs: number | null;
    allowedMimeTypes: string[];
}

/** What the tenant uses right now, counted inside the upload's transaction. */
export interface TenantUsage {
    /** Stored versions plus uploads still in progress. */
    storageBytes: number;
    documents: number;
    userUploadsInProgress: number;
    tenantUploadsInProgress: number;
    queuedJobs: number;
}

export const DEFAULT_LIMITS: UploadLimits = {
    maxFileBytes: MAX_FILE_BYTES_CEILING,
    maxStorageBytes: 50 * GIB,
    maxDocuments: 10_000,
    maxConcurrentUploadsPerUser: 5,
    maxConcurrentUploads: 20,
    maxQueuedJobs: 1_000,
    allowedMimeTypes: UPLOAD_MIME_TYPES,
};

export function effectiveLimits(settings: TenantLimitSettings | null): UploadLimits {
    if (!settings) return DEFAULT_LIMITS;
    const narrowed = settings.allowedMimeTypes.filter((m) =>
        DEFAULT_LIMITS.allowedMimeTypes.includes(m),
    );
    return {
        maxFileBytes: Math.min(
            Number(settings.maxFileBytes ?? DEFAULT_LIMITS.maxFileBytes),
            MAX_FILE_BYTES_CEILING,
        ),
        maxStorageBytes: Number(settings.maxStorageBytes ?? DEFAULT_LIMITS.maxStorageBytes),
        maxDocuments: settings.maxDocuments ?? DEFAULT_LIMITS.maxDocuments,
        maxConcurrentUploadsPerUser:
            settings.maxConcurrentUploadsPerUser ?? DEFAULT_LIMITS.maxConcurrentUploadsPerUser,
        maxConcurrentUploads: settings.maxConcurrentUploads ?? DEFAULT_LIMITS.maxConcurrentUploads,
        maxQueuedJobs: settings.maxQueuedJobs ?? DEFAULT_LIMITS.maxQueuedJobs,
        allowedMimeTypes: narrowed.length > 0 ? narrowed : DEFAULT_LIMITS.allowedMimeTypes,
    };
}

/** Throws the first limit the upload breaks, as an HTTP error with a stable `error` code. */
export function assertWithinLimits(
    request: StartUploadRequest,
    limits: UploadLimits,
    usage: TenantUsage,
): void {
    if (request.sizeBytes > limits.maxFileBytes) {
        throw new PayloadTooLargeException({
            error: 'too_large',
            message: `Files can be at most ${limits.maxFileBytes} bytes`,
        });
    }
    if (!limits.allowedMimeTypes.includes(request.mimeType)) {
        throw new UnsupportedMediaTypeException({
            error: 'unsupported_type',
            message: `Accepted types: ${limits.allowedMimeTypes.join(', ')}`,
        });
    }
    if (usage.storageBytes + request.sizeBytes > limits.maxStorageBytes) {
        throw new UnprocessableEntityException({
            error: 'quota_exceeded',
            message: 'This upload would exceed the storage quota',
        });
    }
    if (usage.documents >= limits.maxDocuments) {
        throw new UnprocessableEntityException({
            error: 'quota_exceeded',
            message: 'The document limit is reached',
        });
    }
    assertCapacity(limits, usage);
}

function assertCapacity(limits: UploadLimits, usage: TenantUsage): void {
    if (usage.userUploadsInProgress >= limits.maxConcurrentUploadsPerUser) {
        throw tooMany('too_many_uploads', 'Finish or cancel an upload in progress first');
    }
    if (usage.tenantUploadsInProgress >= limits.maxConcurrentUploads) {
        throw tooMany('too_many_uploads', 'Too many uploads in progress; try again shortly');
    }
    if (usage.queuedJobs >= limits.maxQueuedJobs) {
        throw tooMany('queue_full', 'Too many documents are waiting to be processed; retry later');
    }
}

function tooMany(error: string, message: string): HttpException {
    return new HttpException({ error, message }, HttpStatus.TOO_MANY_REQUESTS);
}

/** 409 for content the tenant already has (ADR 0006 duplicate rule). */
export function duplicateContent(title: string): ConflictException {
    return new ConflictException({
        error: 'duplicate_content',
        message: `The same file is already uploaded as "${title}"`,
    });
}

export function partCount(sizeBytes: number): number {
    return Math.max(1, Math.ceil(sizeBytes / PART_SIZE_BYTES));
}

/** Expected size of each part: every part is PART_SIZE_BYTES except the last. */
export function expectedPartSize(partNumber: number, sizeBytes: number): number {
    const count = partCount(sizeBytes);
    return partNumber < count ? PART_SIZE_BYTES : sizeBytes - PART_SIZE_BYTES * (count - 1);
}
