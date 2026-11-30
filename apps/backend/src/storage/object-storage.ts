import {
    AbortMultipartUploadCommand,
    CompleteMultipartUploadCommand,
    CreateMultipartUploadCommand,
    HeadObjectCommand,
    ListPartsCommand,
    type Part,
    S3Client,
    UploadPartCommand,
} from '@aws-sdk/client-s3';
import { getSignedUrl } from '@aws-sdk/s3-request-presigner';
import { Injectable, type OnModuleDestroy, ServiceUnavailableException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { SpanStatusCode, trace } from '@opentelemetry/api';
import { type Env } from '../config/env';

/** One part the storage already holds. */
export interface StoredPart {
    partNumber: number;
    etag: string;
    sizeBytes: number;
}

const tracer = trace.getTracer('docqa.backend.storage');
/** ListParts returns at most 1,000 parts a page; 1 GiB / 16 MiB is 64, so one page is normal. */
const MAX_LIST_PAGES = 20;

/**
 * The S3 calls the upload flow needs. Server-side calls go to `S3_ENDPOINT_URL` with a timeout
 * and a span. Part URLs are signed offline for `S3_PUBLIC_URL`, the origin the browser uses.
 * Storage failures become 503 so callers never see SDK internals.
 */
@Injectable()
export class ObjectStorage implements OnModuleDestroy {
    readonly bucket: string;
    private readonly client: S3Client;
    private readonly signer: S3Client;

    constructor(config: ConfigService<Env, true>) {
        this.bucket = config.get('S3_BUCKET', { infer: true });
        const base = {
            region: config.get('S3_REGION', { infer: true }),
            forcePathStyle: true,
            // The SDK's default adds a CRC32 of the (empty) request body to presigned part URLs,
            // which storage then rejects for the real bytes. Send checksums only when required.
            requestChecksumCalculation: 'WHEN_REQUIRED' as const,
            responseChecksumValidation: 'WHEN_REQUIRED' as const,
            credentials: {
                accessKeyId: config.get('S3_ACCESS_KEY', { infer: true }),
                secretAccessKey: config.get('S3_SECRET_KEY', { infer: true }),
            },
        };
        const timeout = config.get('S3_TIMEOUT_MS', { infer: true });
        this.client = new S3Client({
            ...base,
            endpoint: config.get('S3_ENDPOINT_URL', { infer: true }),
            requestHandler: { requestTimeout: timeout, connectionTimeout: timeout },
            maxAttempts: 3,
        });
        this.signer = new S3Client({
            ...base,
            endpoint: config.get('S3_PUBLIC_URL', { infer: true }),
        });
    }

    onModuleDestroy(): void {
        this.client.destroy();
        this.signer.destroy();
    }

    async createMultipart(key: string, contentType: string): Promise<string> {
        const out = await this.call('create_multipart', () =>
            this.client.send(
                new CreateMultipartUploadCommand({
                    Bucket: this.bucket,
                    Key: key,
                    ContentType: contentType,
                }),
            ),
        );
        if (!out.UploadId) throw new ServiceUnavailableException('Storage returned no upload id');
        return out.UploadId;
    }

    /** Presigned PUT URLs for the given parts, valid for `expiresInSeconds`. No network call. */
    presignParts(
        key: string,
        uploadId: string,
        partNumbers: number[],
        expiresInSeconds: number,
    ): Promise<{ partNumber: number; url: string }[]> {
        return Promise.all(
            partNumbers.map(async (partNumber) => ({
                partNumber,
                url: await getSignedUrl(
                    this.signer,
                    new UploadPartCommand({
                        Bucket: this.bucket,
                        Key: key,
                        UploadId: uploadId,
                        PartNumber: partNumber,
                    }),
                    { expiresIn: expiresInSeconds },
                ),
            })),
        );
    }

    async listParts(key: string, uploadId: string): Promise<StoredPart[]> {
        const parts: StoredPart[] = [];
        let marker: string | undefined;
        for (let page = 0; page < MAX_LIST_PAGES; page++) {
            const out = await this.call('list_parts', () =>
                this.client.send(
                    new ListPartsCommand({
                        Bucket: this.bucket,
                        Key: key,
                        UploadId: uploadId,
                        PartNumberMarker: marker,
                    }),
                ),
            );
            parts.push(...(out.Parts ?? []).flatMap(toStoredPart));
            if (!out.IsTruncated) break;
            marker = out.NextPartNumberMarker;
        }
        return parts.sort((a, b) => a.partNumber - b.partNumber);
    }

    async complete(key: string, uploadId: string, parts: StoredPart[]): Promise<void> {
        await this.call('complete_multipart', () =>
            this.client.send(
                new CompleteMultipartUploadCommand({
                    Bucket: this.bucket,
                    Key: key,
                    UploadId: uploadId,
                    MultipartUpload: {
                        Parts: parts.map((p) => ({ PartNumber: p.partNumber, ETag: p.etag })),
                    },
                }),
            ),
        );
    }

    /** Size of a stored object in bytes. */
    async size(key: string): Promise<number> {
        const out = await this.call('head_object', () =>
            this.client.send(new HeadObjectCommand({ Bucket: this.bucket, Key: key })),
        );
        return out.ContentLength ?? 0;
    }

    async abort(key: string, uploadId: string): Promise<void> {
        await this.call('abort_multipart', () =>
            this.client.send(
                new AbortMultipartUploadCommand({
                    Bucket: this.bucket,
                    Key: key,
                    UploadId: uploadId,
                }),
            ),
        );
    }

    private async call<T>(operation: string, fn: () => Promise<T>): Promise<T> {
        return tracer.startActiveSpan(`storage.${operation}`, async (span) => {
            span.setAttribute('storage.bucket', this.bucket);
            try {
                return await fn();
            } catch (err) {
                span.recordException(err as Error);
                span.setStatus({ code: SpanStatusCode.ERROR });
                throw new ServiceUnavailableException({
                    error: 'storage_unavailable',
                    message: `Object storage failed during ${operation}`,
                });
            } finally {
                span.end();
            }
        });
    }
}

function toStoredPart(part: Part): StoredPart[] {
    if (part.PartNumber === undefined || part.ETag === undefined) return [];
    return [{ partNumber: part.PartNumber, etag: part.ETag, sizeBytes: part.Size ?? 0 }];
}
