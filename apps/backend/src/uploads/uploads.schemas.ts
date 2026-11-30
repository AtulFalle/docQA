import { z } from 'zod';
import {
    type CompleteUploadRequest,
    type StartUploadRequest,
    UPLOAD_MIME_TYPES,
    UPLOAD_VISIBILITIES,
} from '@docqa/contracts';
import { MAX_FILE_BYTES_CEILING } from './upload-limits';

export const startUploadSchema: z.ZodType<StartUploadRequest> = z.strictObject({
    filename: z
        .string()
        .trim()
        .min(1)
        .max(512)
        .refine(
            (name) => !/[\\/]/.test(name) && ![...name].some((c) => c.charCodeAt(0) < 0x20),
            'must not contain / \\ or control characters',
        ),
    sizeBytes: z.number().int().min(1).max(MAX_FILE_BYTES_CEILING),
    mimeType: z.enum(UPLOAD_MIME_TYPES),
    sha256: z.string().regex(/^[0-9a-f]{64}$/, 'must be 64 lowercase hex characters'),
});

export const completeUploadSchema: z.ZodType<CompleteUploadRequest> = z.strictObject({
    visibility: z.enum(UPLOAD_VISIBILITIES).optional(),
});
