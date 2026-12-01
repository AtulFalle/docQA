import { ForbiddenException, NotFoundException } from '@nestjs/common';
import { type Principal } from '../auth/principal';
import { type PrismaService } from '../prisma/prisma.service';
import { DocumentsService } from './documents.service';

const owner: Principal = { tenantId: 't-1', userId: 'u-1', role: 'member', groupIds: [] };
const NOW = new Date('2026-12-01T10:00:00Z');

function setup(access: { readable: boolean; manager: boolean }): {
    service: DocumentsService;
    writes: Record<string, unknown[]>;
} {
    const writes: Record<string, unknown[]> = { document: [], versions: [], jobs: [], audits: [] };
    const tx = {
        $queryRaw: async () => [access],
        document: { update: async (args: unknown) => writes['document']?.push(args) },
        documentVersion: { updateMany: async (args: unknown) => writes['versions']?.push(args) },
        job: { create: async ({ data }: { data: unknown }) => writes['jobs']?.push(data) },
        auditLog: { create: async ({ data }: { data: unknown }) => writes['audits']?.push(data) },
    };
    const prisma = {
        withTenant: async (_t: string, fn: (t: typeof tx) => Promise<unknown>) => fn(tx),
    } as unknown as PrismaService;
    return { service: new DocumentsService(prisma), writes };
}

describe('DocumentsService.delete', () => {
    it('hides the document and its versions, queues the vector delete and audits it', async () => {
        const { service, writes } = setup({ readable: true, manager: true });

        await service.delete(owner, 'd-1', NOW);

        const marks = {
            deletedAt: NOW,
            deletedBy: 'u-1',
            purgeAfter: new Date('2026-12-31T10:00:00Z'),
        };
        expect(writes['document']).toEqual([
            { where: { id: 'd-1' }, data: { ...marks, status: 'deleting' } },
        ]);
        expect(writes['versions']).toEqual([
            { where: { documentId: 'd-1', deletedAt: null }, data: marks },
        ]);
        expect(writes['jobs']).toEqual([
            expect.objectContaining({ kind: 'delete', documentId: 'd-1', tenantId: 't-1' }),
        ]);
        expect(writes['audits']).toEqual([
            expect.objectContaining({ action: 'document.delete', resourceId: 'd-1' }),
        ]);
    });

    it('refuses readers who are not managers and hides documents you cannot read', async () => {
        await expect(
            setup({ readable: true, manager: false }).service.delete(owner, 'd-1'),
        ).rejects.toBeInstanceOf(ForbiddenException);
        const hidden = setup({ readable: false, manager: false });
        await expect(hidden.service.delete(owner, 'd-1')).rejects.toBeInstanceOf(NotFoundException);
        expect(hidden.writes['document']).toEqual([]);
    });
});
