import {
    BadRequestException,
    ConflictException,
    ForbiddenException,
    NotFoundException,
} from '@nestjs/common';
import { type Principal } from '../auth/principal';
import { type PrismaService } from '../prisma/prisma.service';
import { DocumentAccessService } from './document-access.service';

const owner: Principal = { tenantId: 't-1', userId: 'u-owner', role: 'member', groupIds: [] };

interface Fake {
    service: DocumentAccessService;
    calls: {
        create: unknown[];
        update: unknown[];
        audits: string[];
        revisions: number;
        jobs: unknown[];
    };
}

function setup(
    options: {
        readable?: boolean;
        manager?: boolean;
        admins?: number;
        existing?: boolean;
        queuedSync?: boolean;
    } = {},
): Fake {
    const { readable = true, manager = true, admins = 1, existing = false } = options;
    const calls: Fake['calls'] = { create: [], update: [], audits: [], revisions: 0, jobs: [] };
    const tx = {
        $queryRaw: async () => [{ readable, manager }],
        user: { findFirst: async () => ({ id: 'u-2' }) },
        group: { findFirst: async () => ({ id: 'g-1' }) },
        documentAcl: {
            findFirst: async () => (existing ? { id: 'acl-1' } : null),
            create: async (args: unknown) => calls.create.push(args),
            update: async (args: unknown) => calls.update.push(args),
            deleteMany: async () => ({ count: 1 }),
            count: async () => admins,
            findMany: async () => [
                {
                    id: 'acl-1',
                    principalType: 'tenant',
                    userId: null,
                    groupId: null,
                    permission: 'read',
                    user: null,
                    group: null,
                },
            ],
        },
        document: {
            update: async () => {
                calls.revisions += 1;
            },
        },
        job: {
            findFirst: async () => (options.queuedSync ? { id: 'job-queued' } : null),
            create: async ({ data }: { data: unknown }) => calls.jobs.push(data),
        },
        auditLog: {
            create: async ({ data }: { data: { action: string } }) =>
                calls.audits.push(data.action),
        },
    };
    const prisma = {
        withTenant: async (_t: string, fn: (t: typeof tx) => Promise<unknown>) => fn(tx),
    } as unknown as PrismaService;
    return { service: new DocumentAccessService(prisma), calls };
}

describe('DocumentAccessService', () => {
    it('grants access, bumps the ACL revision and audits it', async () => {
        const f = setup();

        const result = await f.service.grant(owner, 'd-1', {
            principalType: 'group',
            principalId: 'g-1',
            permission: 'read',
        });

        expect(f.calls.create).toEqual([
            expect.objectContaining({
                data: expect.objectContaining({ groupId: 'g-1', userId: null, permission: 'read' }),
            }),
        ]);
        expect(f.calls.revisions).toBe(1);
        expect(f.calls.audits).toEqual(['document.access.grant']);
        expect(result.entries[0]).toEqual({
            id: 'acl-1',
            principalType: 'tenant',
            principalId: undefined,
            principalName: 'Everyone in the tenant',
            permission: 'read',
        });
    });

    it('queues one permission sync per change, reusing a sync that is still queued', async () => {
        const fresh = setup();
        await fresh.service.revoke(owner, 'd-1', 'acl-1');
        expect(fresh.calls.jobs).toEqual([
            expect.objectContaining({
                tenantId: 't-1',
                kind: 'permission_sync',
                documentId: 'd-1',
                createdBy: 'u-owner',
            }),
        ]);

        const pending = setup({ queuedSync: true });
        await pending.service.revoke(owner, 'd-1', 'acl-1');
        expect(pending.calls.jobs).toEqual([]);
    });

    it("replaces a principal's earlier grant instead of adding a second one", async () => {
        const f = setup({ existing: true });
        await f.service.grant(owner, 'd-1', { principalType: 'tenant', permission: 'write' });
        expect(f.calls.create).toEqual([]);
        expect(f.calls.update).toHaveLength(1);
    });

    it('hides documents you cannot read and refuses readers who are not managers', async () => {
        await expect(setup({ readable: false }).service.get(owner, 'd-1')).rejects.toBeInstanceOf(
            NotFoundException,
        );
        await expect(setup({ manager: false }).service.get(owner, 'd-1')).rejects.toBeInstanceOf(
            ForbiddenException,
        );
    });

    it.each([
        [{ principalType: 'tenant' as const, principalId: 'x', permission: 'read' as const }],
        [{ principalType: 'user' as const, permission: 'read' as const }],
    ])('checks principalId against the principal type (%p)', async (body) => {
        await expect(setup().service.grant(owner, 'd-1', body)).rejects.toBeInstanceOf(
            BadRequestException,
        );
    });

    it('refuses a change that would leave the document without an admin grant', async () => {
        const f = setup({ admins: 0 });
        await expect(f.service.revoke(owner, 'd-1', 'acl-owner')).rejects.toBeInstanceOf(
            ConflictException,
        );
        expect(f.calls.audits).toEqual([]);
    });
});
