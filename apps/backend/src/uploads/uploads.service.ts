import { randomUUID } from 'node:crypto';
import {
    ConflictException,
    GoneException,
    HttpException,
    Injectable,
    NotFoundException,
    UnprocessableEntityException,
} from '@nestjs/common';
import { PinoLogger } from 'nestjs-pino';
import {
    type CompleteUploadRequest,
    type CompleteUploadResponse,
    type StartUploadRequest,
    type UploadPlan,
    VERSION_STATUSES,
    type VersionStatus,
} from '@docqa/contracts';
import { type Principal } from '../auth/principal';
import { PrismaService } from '../prisma/prisma.service';
import { ObjectStorage, type StoredPart } from '../storage/object-storage';
import {
    PART_SIZE_BYTES,
    PART_URL_TTL_SECONDS,
    UPLOAD_TTL_MS,
    assertWithinLimits,
    duplicateContent,
    effectiveLimits,
    expectedPartSize,
    partCount,
} from './upload-limits';
import { type CreatedVersion, type SessionRow, UploadStore } from './upload.store';
import { UploadMetrics } from './uploads.metrics';

/**
 * Presigned multipart uploads (ADR 0006 §4.1). The API only sees small JSON requests; file
 * bytes go from the browser straight to `quarantine/` in object storage, in 16 MiB parts that
 * can be resumed. Completing an upload creates the document, a pending version and a queued
 * ingest job; the worker's dispatcher admits it fairly between tenants.
 */
@Injectable()
export class UploadsService {
    private readonly metrics = new UploadMetrics();

    constructor(
        private readonly prisma: PrismaService,
        private readonly store: UploadStore,
        private readonly storage: ObjectStorage,
        private readonly logger: PinoLogger,
    ) {
        this.logger.setContext(UploadsService.name);
    }

    async start(principal: Principal, body: StartUploadRequest): Promise<UploadPlan> {
        const { tenantId, userId } = principal;
        const uploadId = randomUUID();
        const objectKey = `quarantine/${tenantId}/${uploadId}`;
        const expiresAt = new Date(Date.now() + UPLOAD_TTL_MS);
        let s3UploadId: string;
        try {
            s3UploadId = await this.prisma.withTenant(
                tenantId,
                async (tx) => {
                    const now = new Date();
                    const duplicate = await this.store.duplicateTitle(tx, body.sha256, now);
                    if (duplicate !== undefined) throw duplicateContent(duplicate);
                    const limits = effectiveLimits(await this.store.settings(tx, tenantId));
                    assertWithinLimits(body, limits, await this.store.usage(tx, userId, now));
                    const created = await this.storage.createMultipart(objectKey, body.mimeType);
                    await this.store.createSession(tx, tenantId, {
                        uploadId,
                        userId,
                        filename: body.filename,
                        sizeBytes: body.sizeBytes,
                        mimeType: body.mimeType,
                        sha256: body.sha256,
                        objectKey,
                        s3UploadId: created,
                        partSizeBytes: PART_SIZE_BYTES,
                        expiresAt,
                    });
                    return created;
                },
                { userId },
            );
        } catch (err) {
            this.metrics.end(err instanceof ConflictException ? 'duplicate' : 'refused');
            throw err;
        }
        this.metrics.start(body.mimeType);
        this.logger.info(
            { uploadId, sizeBytes: body.sizeBytes, parts: partCount(body.sizeBytes) },
            'upload.started',
        );
        return this.planFor(
            { uploadId, objectKey, s3UploadId, sizeBytes: body.sizeBytes, expiresAt },
            [],
        );
    }

    /** The parts still missing, with fresh URLs. Used to resume an interrupted upload. */
    async plan(principal: Principal, uploadId: string): Promise<UploadPlan> {
        const session = await this.openSession(principal, uploadId);
        const stored = await this.storage.listParts(session.objectKey, session.s3UploadId);
        return this.planFor(
            {
                uploadId,
                objectKey: session.objectKey,
                s3UploadId: session.s3UploadId,
                sizeBytes: Number(session.declaredSizeBytes),
                expiresAt: session.expiresAt,
            },
            stored.map((p) => p.partNumber),
        );
    }

    async complete(
        principal: Principal,
        uploadId: string,
        body: CompleteUploadRequest,
    ): Promise<CompleteUploadResponse> {
        const { tenantId, userId } = principal;
        const existing = await this.prisma.withTenant(tenantId, (tx) =>
            this.store.session(tx, uploadId, userId),
        );
        if (existing?.status === 'completed' && existing.documentVersionId) {
            const done = await this.prisma.withTenant(tenantId, (tx) =>
                this.store.created(tx, existing.documentVersionId ?? ''),
            );
            if (done) return toResponse(done);
        }
        const session = await this.openSession(principal, uploadId);
        const size = Number(session.declaredSizeBytes);
        const parts = await this.storage.listParts(session.objectKey, session.s3UploadId);
        this.assertAllParts(parts, size);
        await this.storage.complete(session.objectKey, session.s3UploadId, parts);
        const stored = await this.storage.size(session.objectKey);
        if (stored !== size) {
            await this.prisma.withTenant(tenantId, (tx) =>
                this.store.setStatus(tx, uploadId, 'aborted'),
            );
            this.metrics.end('size_mismatch');
            throw new UnprocessableEntityException({
                error: 'size_mismatch',
                message: `Stored ${stored} bytes but ${size} were declared`,
            });
        }
        const created = await this.prisma.withTenant(
            tenantId,
            (tx) => this.store.createDocument(tx, tenantId, session, body.visibility ?? 'private'),
            { userId },
        );
        this.metrics.end('completed', size);
        this.logger.info({ uploadId, ...created }, 'upload.completed');
        return toResponse(created);
    }

    async abort(principal: Principal, uploadId: string): Promise<void> {
        const session = await this.openSession(principal, uploadId);
        await this.storage.abort(session.objectKey, session.s3UploadId);
        await this.prisma.withTenant(principal.tenantId, (tx) =>
            this.store.setStatus(tx, uploadId, 'aborted'),
        );
        this.metrics.end('aborted');
    }

    /** The caller's upload, still open. 404 if not theirs, 410 once it ended or expired. */
    private async openSession(principal: Principal, uploadId: string): Promise<SessionRow> {
        const session = await this.prisma.withTenant(principal.tenantId, (tx) =>
            this.store.session(tx, uploadId, principal.userId),
        );
        if (!session)
            throw new NotFoundException({ error: 'not_found', message: 'Upload not found' });
        if (session.status === 'initiated' && session.expiresAt <= new Date()) {
            await this.prisma.withTenant(principal.tenantId, (tx) =>
                this.store.setStatus(tx, uploadId, 'expired'),
            );
            throw new GoneException({
                error: 'upload_expired',
                message: 'This upload has expired',
            });
        }
        if (session.status !== 'initiated') {
            throw new GoneException({
                error: `upload_${session.status}`,
                message: `This upload is ${session.status}`,
            });
        }
        return session;
    }

    private assertAllParts(parts: StoredPart[], sizeBytes: number): void {
        const count = partCount(sizeBytes);
        const byNumber = new Map(parts.map((p) => [p.partNumber, p]));
        const missing: number[] = [];
        for (let n = 1; n <= count; n++) {
            const part = byNumber.get(n);
            if (!part || part.sizeBytes !== expectedPartSize(n, sizeBytes)) missing.push(n);
        }
        if (missing.length > 0 || parts.length !== count) {
            this.metrics.end('incomplete');
            throw new HttpException(
                {
                    error: 'upload_incomplete',
                    message: `Parts missing or the wrong size: ${missing.slice(0, 10).join(', ') || 'extra parts'}`,
                },
                409,
            );
        }
    }

    private async planFor(target: PlanTarget, uploadedParts: number[]): Promise<UploadPlan> {
        const { uploadId, sizeBytes, expiresAt } = target;
        const count = partCount(sizeBytes);
        const done = new Set(uploadedParts);
        const missing = Array.from({ length: count }, (_, i) => i + 1).filter((n) => !done.has(n));
        const partUrls = await this.storage.presignParts(
            target.objectKey,
            target.s3UploadId,
            missing,
            PART_URL_TTL_SECONDS,
        );
        return {
            uploadId,
            status: 'initiated',
            partSizeBytes: PART_SIZE_BYTES,
            partCount: count,
            uploadedParts: [...done].sort((a, b) => a - b),
            partUrls,
            urlsExpireAt: new Date(Date.now() + PART_URL_TTL_SECONDS * 1000).toISOString(),
            expiresAt: expiresAt.toISOString(),
        };
    }
}

interface PlanTarget {
    uploadId: string;
    objectKey: string;
    s3UploadId: string;
    sizeBytes: number;
    expiresAt: Date;
}

function toResponse(created: CreatedVersion): CompleteUploadResponse {
    return {
        documentId: created.documentId,
        documentVersionId: created.documentVersionId,
        jobId: created.jobId,
        status: toVersionStatus(created.status),
    };
}

function isVersionStatus(status: string): status is VersionStatus {
    return (VERSION_STATUSES as readonly string[]).includes(status);
}

function toVersionStatus(status: string): VersionStatus {
    return isVersionStatus(status) ? status : 'pending';
}
