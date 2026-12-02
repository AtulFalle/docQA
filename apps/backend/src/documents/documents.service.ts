import { Injectable, NotFoundException } from '@nestjs/common';
import {
    type DocumentListQuery,
    type DocumentSummary,
    type JobProgress,
    JOB_STATUSES,
    type Page,
    REJECTION_REASONS,
    VERSION_STATUSES,
} from '@docqa/contracts';
import { audit } from '../admin/audit';
import { type Principal } from '../auth/principal';
import { type Prisma } from '../generated/prisma/client';
import { PrismaService } from '../prisma/prisma.service';
import { requireManager } from './document-access.service';

export const DEFAULT_PAGE_SIZE = 25;
export const MAX_PAGE_SIZE = 100;
/** ADR 0006 §9 placeholder until ADR 0004 settles retention: deleted documents are kept 30 days. */
export const PURGE_AFTER_DAYS = 30;
const DAY_MS = 86_400_000;
const DELETE_PRIORITY = 100;

type Tx = Prisma.TransactionClient;

const VERSION_FIELDS = {
    id: true,
    status: true,
    rejectionReason: true,
    sizeBytes: true,
    declaredMime: true,
    detectedMime: true,
    pageCount: true,
    injectionRiskScore: true,
} satisfies Prisma.DocumentVersionSelect;

const JOB_FIELDS = {
    id: true,
    status: true,
    step: true,
    progressCurrent: true,
    progressTotal: true,
    errorCode: true,
} satisfies Prisma.JobSelect;

type VersionRow = Prisma.DocumentVersionGetPayload<{ select: typeof VERSION_FIELDS }>;
type JobRow = Prisma.JobGetPayload<{ select: typeof JOB_FIELDS }>;

/**
 * Documents the user may read (`accessible_document_ids`, ADR 0006), newest first, each with
 * its newest version's status and ingest job progress. The cursor is the last document's id;
 * order is creation time, then id, so seeded documents with non-time-ordered ids sort right.
 */
@Injectable()
export class DocumentsService {
    constructor(private readonly prisma: PrismaService) {}

    list(principal: Principal, query: DocumentListQuery): Promise<Page<DocumentSummary>> {
        const limit = Math.min(query.limit ?? DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE);
        return this.prisma.withTenant(
            principal.tenantId,
            async (tx) => {
                const ids = await accessibleIds(tx, principal.userId);
                const documents = await tx.document.findMany({
                    where: {
                        id: { in: ids },
                        deletedAt: null,
                    },
                    orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
                    ...(query.cursor ? { cursor: { id: query.cursor }, skip: 1 } : {}),
                    take: limit + 1,
                    select: {
                        id: true,
                        title: true,
                        createdAt: true,
                        versions: {
                            where: { deletedAt: null },
                            orderBy: { version: 'desc' },
                            take: 1,
                            select: VERSION_FIELDS,
                        },
                    },
                });
                const page = documents.slice(0, limit);
                const jobs = await latestJobs(
                    tx,
                    page.flatMap((d) => d.versions.map((v) => v.id)),
                );
                const managed = await manageableIds(
                    tx,
                    principal.userId,
                    page.map((d) => d.id),
                );
                const items = page.flatMap((d) => {
                    const version = d.versions[0];
                    if (!version) return [];
                    return [toSummary(d, version, jobs.get(version.id), managed.has(d.id))];
                });
                const last = page.at(-1);
                return documents.length > limit && last
                    ? { items, nextCursor: last.id }
                    : { items };
            },
            { userId: principal.userId },
        );
    }

    /**
     * Deletes a document (ADR 0006 §4.4, step 1): its managers only. The document and its
     * versions are marked deleted at once, so lists and search stop showing it and the same file
     * can be uploaded again; a `delete` job removes its vectors. Rows, chunks and the raw file
     * stay until `purge_after` (30 days), and the change is audited.
     */
    delete(principal: Principal, documentId: string, now: Date = new Date()): Promise<void> {
        const purgeAfter = new Date(now.getTime() + PURGE_AFTER_DAYS * DAY_MS);
        return this.prisma.withTenant(
            principal.tenantId,
            async (tx) => {
                await requireManager(tx, principal, documentId);
                const marks = { deletedAt: now, deletedBy: principal.userId, purgeAfter };
                await tx.document.update({
                    where: { id: documentId },
                    data: { ...marks, status: 'deleting' },
                });
                await tx.documentVersion.updateMany({
                    where: { documentId, deletedAt: null },
                    data: marks,
                });
                await tx.job.create({
                    data: {
                        tenantId: principal.tenantId,
                        kind: 'delete',
                        priority: DELETE_PRIORITY,
                        documentId,
                        createdBy: principal.userId,
                    },
                });
                await audit(tx, principal, {
                    action: 'document.delete',
                    resourceType: 'document',
                    resourceId: documentId,
                    details: { purgeAfter: purgeAfter.toISOString() },
                });
            },
            { userId: principal.userId },
        );
    }

    /** One job the user started (admins see every job in the tenant). */
    async job(principal: Principal, jobId: string): Promise<JobProgress> {
        const job = await this.prisma.withTenant(principal.tenantId, (tx) =>
            tx.job.findFirst({
                where: {
                    id: jobId,
                    ...(principal.role === 'admin' ? {} : { createdBy: principal.userId }),
                },
                select: JOB_FIELDS,
            }),
        );
        if (!job) throw new NotFoundException({ error: 'not_found', message: 'Job not found' });
        return toJobProgress(job);
    }
}

async function accessibleIds(tx: Tx, userId: string): Promise<string[]> {
    const rows = await tx.$queryRaw<{ id: string }[]>`
        SELECT accessible_document_ids(${userId}::uuid) AS id`;
    return rows.map((r) => r.id);
}

/** Which of `documentIds` the user may manage (an `admin` grant, or tenant admin). */
async function manageableIds(tx: Tx, userId: string, documentIds: string[]): Promise<Set<string>> {
    if (documentIds.length === 0) return new Set();
    const rows = await tx.$queryRaw<{ id: string }[]>`
        SELECT accessible_document_ids(${userId}::uuid, 'admin', ${documentIds}::uuid[]) AS id`;
    return new Set(rows.map((r) => r.id));
}

async function latestJobs(tx: Tx, versionIds: string[]): Promise<Map<string, JobRow>> {
    if (versionIds.length === 0) return new Map();
    const jobs = await tx.job.findMany({
        where: { documentVersionId: { in: versionIds }, kind: 'ingest' },
        orderBy: { createdAt: 'desc' },
        select: { ...JOB_FIELDS, documentVersionId: true },
    });
    const byVersion = new Map<string, JobRow>();
    for (const { documentVersionId, ...job } of jobs) {
        if (documentVersionId && !byVersion.has(documentVersionId))
            byVersion.set(documentVersionId, job);
    }
    return byVersion;
}

function toSummary(
    document: { id: string; title: string; createdAt: Date },
    version: VersionRow,
    job: JobRow | undefined,
    canManageAccess: boolean,
): DocumentSummary {
    const rejection = oneOf(REJECTION_REASONS, version.rejectionReason);
    const mimeType = version.detectedMime ?? version.declaredMime;
    // Only managers see how much of a document injection screening excluded.
    const risk = canManageAccess ? version.injectionRiskScore : null;
    return {
        id: document.id,
        title: document.title,
        status: oneOf(VERSION_STATUSES, version.status) ?? 'pending',
        sizeBytes: Number(version.sizeBytes),
        createdAt: document.createdAt.toISOString(),
        ...(rejection ? { rejectionReason: rejection } : {}),
        ...(mimeType ? { mimeType } : {}),
        ...(version.pageCount === null ? {} : { pageCount: version.pageCount }),
        ...(job ? { job: toJobProgress(job) } : {}),
        canManageAccess,
        ...(risk ? { injectionRiskScore: risk } : {}),
    };
}

function toJobProgress(job: JobRow): JobProgress {
    return {
        id: job.id,
        status: oneOf(JOB_STATUSES, job.status) ?? 'queued',
        ...(job.step ? { step: job.step } : {}),
        ...(job.progressCurrent === null ? {} : { progressCurrent: job.progressCurrent }),
        ...(job.progressTotal === null ? {} : { progressTotal: job.progressTotal }),
        ...(job.errorCode ? { errorCode: job.errorCode } : {}),
    };
}

/** The value if it belongs to the value set, else undefined. */
function oneOf<T extends string>(values: readonly T[], value: string | null): T | undefined {
    return values.find((v) => v === value);
}
