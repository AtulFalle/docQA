import { NotFoundException } from '@nestjs/common';
import { type Principal } from '../auth/principal';
import { type PrismaService } from '../prisma/prisma.service';
import { DocumentsService } from './documents.service';

const member: Principal = { tenantId: 't-1', userId: 'u-1', role: 'member', groupIds: [] };

function version(id: string, status: string) {
    return {
        id,
        status,
        rejectionReason: status === 'rejected' ? 'too_many_pages' : null,
        sizeBytes: 2048n,
        declaredMime: 'application/pdf',
        detectedMime: null,
        pageCount: status === 'ready' ? 12 : null,
        injectionRiskScore: 0.25,
    };
}

function setup(documents: unknown[], jobs: unknown[] = [], job: unknown = null) {
    const tx = {
        $queryRaw: jest.fn(async () => [{ id: 'd-2' }, { id: 'd-1' }]),
        document: { findMany: jest.fn(async () => documents) },
        job: { findMany: jest.fn(async () => jobs), findFirst: jest.fn(async () => job) },
    };
    const prisma = {
        withTenant: jest.fn(async (_t: string, fn: (t: unknown) => Promise<unknown>) => fn(tx)),
    } as unknown as PrismaService;
    return { tx, service: new DocumentsService(prisma) };
}

describe('DocumentsService', () => {
    it('lists readable documents with the newest version status and job progress', async () => {
        const { tx, service } = setup(
            [
                {
                    id: 'd-2',
                    title: 'b.pdf',
                    createdAt: new Date('2026-11-30T10:00:00Z'),
                    versions: [version('v-2', 'processing')],
                },
                {
                    id: 'd-1',
                    title: 'a.pdf',
                    createdAt: new Date('2026-11-30T09:00:00Z'),
                    versions: [version('v-1', 'rejected')],
                },
            ],
            [
                {
                    id: 'j-2',
                    status: 'running',
                    step: 'extract',
                    progressCurrent: 640,
                    progressTotal: 2000,
                    errorCode: null,
                    documentVersionId: 'v-2',
                },
            ],
        );

        // First call: readable documents; second: the ones the member may manage (admin grant).
        tx.$queryRaw
            .mockResolvedValueOnce([{ id: 'd-2' }, { id: 'd-1' }])
            .mockResolvedValueOnce([{ id: 'd-1' }]);

        const page = await service.list(member, {});

        expect(tx.document.findMany).toHaveBeenCalledWith(
            expect.objectContaining({
                where: { id: { in: ['d-2', 'd-1'] }, deletedAt: null },
                take: 26,
            }),
        );
        expect(page.nextCursor).toBeUndefined();
        expect(page.items).toEqual([
            {
                id: 'd-2',
                title: 'b.pdf',
                status: 'processing',
                sizeBytes: 2048,
                mimeType: 'application/pdf',
                createdAt: '2026-11-30T10:00:00.000Z',
                job: {
                    id: 'j-2',
                    status: 'running',
                    step: 'extract',
                    progressCurrent: 640,
                    progressTotal: 2000,
                },
                canManageAccess: false,
            },
            {
                id: 'd-1',
                title: 'a.pdf',
                status: 'rejected',
                rejectionReason: 'too_many_pages',
                sizeBytes: 2048,
                mimeType: 'application/pdf',
                createdAt: '2026-11-30T09:00:00.000Z',
                canManageAccess: true,
                // Only managers see how much of a document screening excluded.
                injectionRiskScore: 0.25,
            },
        ]);
    });

    it('returns a cursor when there are more documents than the page holds', async () => {
        const rows = ['d-3', 'd-2', 'd-1'].map((id) => ({
            id,
            title: id,
            createdAt: new Date(0),
            versions: [version(`v-${id}`, 'ready')],
        }));
        const { tx, service } = setup(rows);

        const page = await service.list(member, { limit: 2, cursor: 'd-9' });

        expect(page.items).toHaveLength(2);
        expect(page.nextCursor).toBe('d-2');
        expect(tx.document.findMany).toHaveBeenCalledWith(
            expect.objectContaining({
                where: { id: { in: ['d-2', 'd-1'] }, deletedAt: null },
                orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
                cursor: { id: 'd-9' },
                skip: 1,
            }),
        );
    });

    it("shows a member only their own jobs and 404s for others'", async () => {
        const { tx, service } = setup([], [], null);

        await expect(service.job(member, 'j-1')).rejects.toBeInstanceOf(NotFoundException);
        expect(tx.job.findFirst).toHaveBeenCalledWith(
            expect.objectContaining({ where: { id: 'j-1', createdBy: 'u-1' } }),
        );
    });

    it('lets an admin read any job in the tenant', async () => {
        const job = {
            id: 'j-1',
            status: 'succeeded',
            step: 'done',
            progressCurrent: null,
            progressTotal: null,
            errorCode: null,
        };
        const { tx, service } = setup([], [], job);

        const result = await service.job({ ...member, role: 'admin' }, 'j-1');

        expect(result).toEqual({ id: 'j-1', status: 'succeeded', step: 'done' });
        expect(tx.job.findFirst).toHaveBeenCalledWith(
            expect.objectContaining({ where: { id: 'j-1' } }),
        );
    });
});
