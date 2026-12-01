import {
    BadRequestException,
    ConflictException,
    type ExecutionContext,
    ForbiddenException,
    NotFoundException,
} from '@nestjs/common';
import { type Principal } from '../auth/principal';
import { Prisma } from '../generated/prisma/client';
import { type PrismaService } from '../prisma/prisma.service';
import { AdminGuard } from './admin.guard';
import { AdminService } from './admin.service';

const admin: Principal = { tenantId: 't-1', userId: 'admin-1', role: 'admin', groupIds: [] };
const row = {
    id: 'user-2',
    email: 'u2@example.test',
    displayName: null,
    role: 'member',
    deactivatedAt: null,
    lastLoginAt: null,
    groupMemberships: [{ groupId: 'g-2' }, { groupId: 'g-1' }],
};

function setup(overrides: Record<string, unknown> = {}): {
    service: AdminService;
    audits: Array<{ action: string; resourceId: string }>;
    tenants: string[];
} {
    const audits: Array<{ action: string; resourceId: string }> = [];
    const tenants: string[] = [];
    const tx = {
        user: {
            findFirst: async ({ where }: { where: { id: string } }) =>
                where.id === 'missing' ? null : { id: where.id },
            update: async () => ({ ...row, role: 'admin' }),
        },
        group: {
            findFirst: async ({ where }: { where: { id: string } }) =>
                where.id === 'missing' ? null : { id: where.id },
            create: async () => ({
                id: 'g-new',
                name: 'finance',
                source: 'local',
                createdAt: new Date('2026-12-01T00:00:00Z'),
                _count: { memberships: 0 },
            }),
        },
        groupMembership: {
            findUnique: async () => null,
            create: async () => ({}),
            deleteMany: async () => ({ count: 0 }),
        },
        auditLog: {
            create: async ({ data }: { data: { action: string; resourceId: string } }) => {
                audits.push({ action: data.action, resourceId: data.resourceId });
            },
        },
        ...overrides,
    };
    const prisma = {
        withTenant: async (tenantId: string, fn: (t: typeof tx) => Promise<unknown>) => {
            tenants.push(tenantId);
            return fn(tx);
        },
    } as unknown as PrismaService;
    return { service: new AdminService(prisma), audits, tenants };
}

describe('AdminService', () => {
    it('updates a user in the admin tenant and audits the changed fields', async () => {
        const { service, audits, tenants } = setup();

        await expect(service.updateUser(admin, 'user-2', { role: 'admin' })).resolves.toEqual({
            id: 'user-2',
            email: 'u2@example.test',
            displayName: undefined,
            role: 'admin',
            deactivated: false,
            lastLoginAt: undefined,
            groupIds: ['g-1', 'g-2'],
        });
        expect(tenants).toEqual(['t-1']);
        expect(audits).toEqual([{ action: 'user.update', resourceId: 'user-2' }]);
    });

    it.each([{ role: 'member' as const }, { deactivated: true }])(
        'refuses to let admins lock themselves out (%p)',
        async (body) => {
            const { service, audits } = setup();
            await expect(service.updateUser(admin, 'admin-1', body)).rejects.toBeInstanceOf(
                BadRequestException,
            );
            expect(audits).toEqual([]);
        },
    );

    it('reports users and groups of other tenants as missing', async () => {
        const { service } = setup();
        await expect(
            service.updateUser(admin, 'missing', { deactivated: true }),
        ).rejects.toBeInstanceOf(NotFoundException);
        await expect(service.addMember(admin, 'missing', 'user-2')).rejects.toBeInstanceOf(
            NotFoundException,
        );
    });

    it('maps a duplicate group name to 409', async () => {
        const duplicate = new Prisma.PrismaClientKnownRequestError('dup', {
            code: 'P2002',
            clientVersion: 'test',
        });
        const { service } = setup({
            group: {
                create: async () => {
                    throw duplicate;
                },
            },
        });
        await expect(service.createGroup(admin, { name: 'hr' })).rejects.toBeInstanceOf(
            ConflictException,
        );
    });

    it('adds a member once: a repeated PUT writes no second audit entry', async () => {
        const first = setup();
        await first.service.addMember(admin, 'g-1', 'user-2');
        expect(first.audits).toEqual([{ action: 'group.member.add', resourceId: 'g-1' }]);

        const again = setup({
            groupMembership: { findUnique: async () => ({}), create: async () => ({}) },
        });
        await again.service.addMember(admin, 'g-1', 'user-2');
        expect(again.audits).toEqual([]);
    });

    it('returns 404 when removing someone who is not a member', async () => {
        const { service, audits } = setup();
        await expect(service.removeMember(admin, 'g-1', 'user-2')).rejects.toBeInstanceOf(
            NotFoundException,
        );
        expect(audits).toEqual([]);
    });
});

describe('AdminGuard', () => {
    function context(principal?: Principal): ExecutionContext {
        return {
            switchToHttp: () => ({ getRequest: () => ({ headers: {}, principal }) }),
        } as unknown as ExecutionContext;
    }

    it('lets tenant admins through and refuses members', () => {
        const guard = new AdminGuard();
        expect(guard.canActivate(context(admin))).toBe(true);
        expect(() => guard.canActivate(context({ ...admin, role: 'member' }))).toThrow(
            ForbiddenException,
        );
        expect(() => guard.canActivate(context())).toThrow(ForbiddenException);
    });
});
