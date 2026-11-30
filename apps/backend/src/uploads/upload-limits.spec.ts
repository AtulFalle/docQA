import { HttpException } from '@nestjs/common';
import { type StartUploadRequest } from '@docqa/contracts';
import {
    DEFAULT_LIMITS,
    MAX_FILE_BYTES_CEILING,
    PART_SIZE_BYTES,
    type TenantUsage,
    assertWithinLimits,
    effectiveLimits,
    expectedPartSize,
    partCount,
} from './upload-limits';

const request: StartUploadRequest = {
    filename: 'report.pdf',
    sizeBytes: 1000,
    mimeType: 'application/pdf',
    sha256: 'a'.repeat(64),
};

const idle: TenantUsage = {
    storageBytes: 0,
    documents: 0,
    userUploadsInProgress: 0,
    tenantUploadsInProgress: 0,
    queuedJobs: 0,
};

function refusal(fn: () => void): { status: number; error: unknown } {
    try {
        fn();
    } catch (err) {
        if (err instanceof HttpException) {
            const body = err.getResponse();
            const error =
                typeof body === 'object' && body !== null && 'error' in body
                    ? body.error
                    : undefined;
            return { status: err.getStatus(), error };
        }
        throw err;
    }
    throw new Error('expected a refusal');
}

describe('upload limits', () => {
    it('uses the ADR defaults when the tenant has no settings', () => {
        expect(effectiveLimits(null)).toBe(DEFAULT_LIMITS);
    });

    it('lets a tenant narrow limits but never exceed the 1 GiB ceiling', () => {
        const limits = effectiveLimits({
            maxFileBytes: BigInt(MAX_FILE_BYTES_CEILING) * 2n,
            maxStorageBytes: 10n,
            maxDocuments: null,
            maxConcurrentUploadsPerUser: 1,
            maxConcurrentUploads: null,
            maxQueuedJobs: null,
            allowedMimeTypes: ['text/plain', 'image/png'],
        });
        expect(limits.maxFileBytes).toBe(MAX_FILE_BYTES_CEILING);
        expect(limits.maxStorageBytes).toBe(10);
        expect(limits.maxConcurrentUploadsPerUser).toBe(1);
        expect(limits.maxDocuments).toBe(DEFAULT_LIMITS.maxDocuments);
        expect(limits.allowedMimeTypes).toEqual(['text/plain']);
    });

    it('accepts an upload within every limit', () => {
        expect(() => assertWithinLimits(request, DEFAULT_LIMITS, idle)).not.toThrow();
    });

    it.each([
        [
            'too large',
            { ...request, sizeBytes: MAX_FILE_BYTES_CEILING + 1 },
            idle,
            413,
            'too_large',
        ],
        [
            'over the storage quota',
            request,
            { ...idle, storageBytes: DEFAULT_LIMITS.maxStorageBytes },
            422,
            'quota_exceeded',
        ],
        ['at the document limit', request, { ...idle, documents: 10_000 }, 422, 'quota_exceeded'],
        [
            '5 uploads in progress',
            request,
            { ...idle, userUploadsInProgress: 5 },
            429,
            'too_many_uploads',
        ],
        [
            '20 tenant uploads',
            request,
            { ...idle, tenantUploadsInProgress: 20 },
            429,
            'too_many_uploads',
        ],
        ['1,000 queued jobs', request, { ...idle, queuedJobs: 1000 }, 429, 'queue_full'],
    ])('refuses an upload %s', (_name, body, usage, status, error) => {
        expect(refusal(() => assertWithinLimits(body, DEFAULT_LIMITS, usage))).toEqual({
            status,
            error,
        });
    });

    it('refuses a type the tenant narrowed away', () => {
        const limits = { ...DEFAULT_LIMITS, allowedMimeTypes: ['text/plain'] };
        expect(refusal(() => assertWithinLimits(request, limits, idle))).toEqual({
            status: 415,
            error: 'unsupported_type',
        });
    });

    it('splits a file into 16 MiB parts with a shorter last part', () => {
        expect(partCount(1)).toBe(1);
        expect(partCount(PART_SIZE_BYTES)).toBe(1);
        expect(partCount(MAX_FILE_BYTES_CEILING)).toBe(64);
        const size = PART_SIZE_BYTES * 2 + 5;
        expect(partCount(size)).toBe(3);
        expect(expectedPartSize(1, size)).toBe(PART_SIZE_BYTES);
        expect(expectedPartSize(3, size)).toBe(5);
    });
});
