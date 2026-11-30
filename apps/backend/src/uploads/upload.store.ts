import { Injectable } from '@nestjs/common';
import { type UploadVisibility } from '@docqa/contracts';
import { type Prisma } from '../generated/prisma/client';
import { type TenantLimitSettings, type TenantUsage } from './upload-limits';

type Tx = Prisma.TransactionClient;

/** Versions that block the same content from being uploaded again (ADR 0006 duplicate rule). */
const LIVE_VERSION = {
    deletedAt: null,
    supersededAt: null,
    status: { notIn: ['failed', 'rejected'] },
} satisfies Prisma.DocumentVersionWhereInput;

/** Interactive uploads run before bulk work (#156 lanes). */
const INTERACTIVE_PRIORITY = 100;

export interface SessionRow {
    id: string;
    userId: string;
    declaredFilename: string;
    declaredSizeBytes: bigint;
    declaredMime: string;
    objectKey: string;
    s3UploadId: string;
    partSizeBytes: number;
    status: string;
    expiresAt: Date;
    documentVersionId: string | null;
}

export interface NewSession {
    uploadId: string;
    userId: string;
    filename: string;
    sizeBytes: number;
    mimeType: string;
    sha256: string;
    objectKey: string;
    s3UploadId: string;
    partSizeBytes: number;
    expiresAt: Date;
}

export interface CreatedVersion {
    documentId: string;
    documentVersionId: string;
    jobId: string;
    status: string;
}

/** Prisma access for uploads. Every method runs inside the caller's tenant transaction. */
@Injectable()
export class UploadStore {
    settings(tx: Tx, tenantId: string): Promise<TenantLimitSettings | null> {
        return tx.tenantSettings.findUnique({
            where: { tenantId },
            select: {
                maxFileBytes: true,
                maxStorageBytes: true,
                maxDocuments: true,
                maxConcurrentUploadsPerUser: true,
                maxConcurrentUploads: true,
                maxQueuedJobs: true,
                allowedMimeTypes: true,
            },
        });
    }

    async usage(tx: Tx, userId: string, now: Date): Promise<TenantUsage> {
        const inProgress = { status: 'initiated', expiresAt: { gt: now } };
        const [stored, pending, documents, mine, all, queued] = await Promise.all([
            tx.documentVersion.aggregate({ where: { deletedAt: null }, _sum: { sizeBytes: true } }),
            tx.uploadSession.aggregate({ where: inProgress, _sum: { declaredSizeBytes: true } }),
            tx.document.count({ where: { deletedAt: null } }),
            tx.uploadSession.count({ where: { ...inProgress, userId } }),
            tx.uploadSession.count({ where: inProgress }),
            tx.job.count({ where: { status: 'queued' } }),
        ]);
        return {
            storageBytes:
                Number(stored._sum.sizeBytes ?? 0n) + Number(pending._sum.declaredSizeBytes ?? 0n),
            documents,
            userUploadsInProgress: mine,
            tenantUploadsInProgress: all,
            queuedJobs: queued,
        };
    }

    /** Title of a live document with this content, or of an upload of it in progress. */
    async duplicateTitle(tx: Tx, sha256: string, now: Date): Promise<string | undefined> {
        const version = await tx.documentVersion.findFirst({
            where: { ...LIVE_VERSION, contentHash: sha256 },
            select: { document: { select: { title: true } } },
        });
        if (version) return version.document.title;
        const session = await tx.uploadSession.findFirst({
            where: {
                declaredSha256: sha256,
                OR: [
                    { status: 'initiated', expiresAt: { gt: now } },
                    { status: 'completed', documentVersion: LIVE_VERSION },
                ],
            },
            select: { declaredFilename: true },
        });
        return session?.declaredFilename;
    }

    async createSession(tx: Tx, tenantId: string, s: NewSession): Promise<void> {
        await tx.uploadSession.create({
            data: {
                id: s.uploadId,
                tenantId,
                userId: s.userId,
                declaredFilename: s.filename,
                declaredSizeBytes: BigInt(s.sizeBytes),
                declaredMime: s.mimeType,
                declaredSha256: s.sha256,
                objectKey: s.objectKey,
                s3UploadId: s.s3UploadId,
                partSizeBytes: s.partSizeBytes,
                expiresAt: s.expiresAt,
            },
        });
    }

    session(tx: Tx, uploadId: string, userId: string): Promise<SessionRow | null> {
        return tx.uploadSession.findFirst({
            where: { id: uploadId, userId },
            select: {
                id: true,
                userId: true,
                declaredFilename: true,
                declaredSizeBytes: true,
                declaredMime: true,
                objectKey: true,
                s3UploadId: true,
                partSizeBytes: true,
                status: true,
                expiresAt: true,
                documentVersionId: true,
            },
        });
    }

    async setStatus(tx: Tx, uploadId: string, status: 'aborted' | 'expired'): Promise<void> {
        await tx.uploadSession.update({ where: { id: uploadId }, data: { status } });
    }

    /** The version and job a completed session already created (complete is idempotent). */
    async created(tx: Tx, documentVersionId: string): Promise<CreatedVersion | null> {
        const version = await tx.documentVersion.findUnique({
            where: { id: documentVersionId },
            select: { id: true, documentId: true, status: true },
        });
        if (!version) return null;
        const job = await tx.job.findFirst({
            where: { documentVersionId, kind: 'ingest' },
            orderBy: { createdAt: 'desc' },
            select: { id: true },
        });
        return {
            documentId: version.documentId,
            documentVersionId: version.id,
            jobId: job?.id ?? '',
            status: version.status,
        };
    }

    /**
     * Turns a fully uploaded session into a document, its first version (pending), the
     * uploader's admin grant (plus a tenant-wide read grant when shared) and a queued ingest job.
     */
    async createDocument(
        tx: Tx,
        tenantId: string,
        session: SessionRow,
        visibility: UploadVisibility,
    ): Promise<CreatedVersion> {
        const userId = session.userId;
        const document = await tx.document.create({
            data: { tenantId, title: session.declaredFilename, createdBy: userId },
            select: { id: true },
        });
        const version = await tx.documentVersion.create({
            data: {
                tenantId,
                documentId: document.id,
                version: 1,
                quarantineKey: session.objectKey,
                sizeBytes: session.declaredSizeBytes,
                declaredMime: session.declaredMime,
                originalFilename: session.declaredFilename,
                createdBy: userId,
            },
            select: { id: true, status: true },
        });
        await tx.documentAcl.createMany({
            data: grants(tenantId, document.id, userId, visibility),
        });
        const job = await tx.job.create({
            data: {
                tenantId,
                kind: 'ingest',
                priority: INTERACTIVE_PRIORITY,
                documentId: document.id,
                documentVersionId: version.id,
                createdBy: userId,
            },
            select: { id: true },
        });
        await tx.uploadSession.update({
            where: { id: session.id },
            data: { status: 'completed', documentId: document.id, documentVersionId: version.id },
        });
        return {
            documentId: document.id,
            documentVersionId: version.id,
            jobId: job.id,
            status: version.status,
        };
    }
}

function grants(
    tenantId: string,
    documentId: string,
    userId: string,
    visibility: UploadVisibility,
): Prisma.DocumentAclCreateManyInput[] {
    const owner = {
        tenantId,
        documentId,
        principalType: 'user',
        userId,
        permission: 'admin',
        grantedBy: userId,
    };
    if (visibility === 'private') return [owner];
    return [
        owner,
        { tenantId, documentId, principalType: 'tenant', permission: 'read', grantedBy: userId },
    ];
}
