import { UnauthorizedException } from '@nestjs/common';
import { type PrismaService } from '../prisma/prisma.service';
import { OidcUsersService } from './oidc-users.service';
import { type OidcClaims } from './oidc-verifier';

const claims: OidcClaims = {
    issuer: 'http://localhost:8180/realms/docqa',
    subject: 'sub-1',
    tenantId: 'tenant-a',
    groups: ['hr', 'unknown'],
    isAdmin: false,
    email: 'hr@example.test',
    name: 'HR One',
};

interface Fake {
    service: OidcUsersService;
    tenants: string[];
    upserts: unknown[];
    deactivated: boolean;
}

function fake(tenant: { status: string; deletedAt: Date | null } | null): Fake {
    const state: Fake = { tenants: [], upserts: [], deactivated: false } as unknown as Fake;
    const tx = {
        tenant: { findUnique: async () => tenant },
        user: {
            upsert: async (args: unknown) => {
                state.upserts.push(args);
                return { id: 'user-1', deactivatedAt: state.deactivated ? new Date() : null };
            },
        },
        group: {
            findMany: async ({ where }: { where: { name: { in: string[] } } }) =>
                where.name.in.includes('hr') ? [{ id: 'group-hr' }] : [],
        },
    };
    const prisma = {
        withTenant: async (tenantId: string, fn: (t: typeof tx) => Promise<unknown>) => {
            state.tenants.push(tenantId);
            return fn(tx);
        },
    } as unknown as PrismaService;
    state.service = new OidcUsersService(prisma);
    return state;
}

const active = { status: 'active', deletedAt: null };

describe('OidcUsersService', () => {
    it('provisions the user inside the token tenant and resolves known groups', async () => {
        const f = fake(active);

        await expect(f.service.principal(claims)).resolves.toEqual({
            tenantId: 'tenant-a',
            userId: 'user-1',
            role: 'member',
            groupIds: ['group-hr'],
        });
        expect(f.tenants).toEqual(['tenant-a']);
        expect(f.upserts[0]).toMatchObject({
            where: {
                tenantId_idpIssuer_externalSubject: {
                    tenantId: 'tenant-a',
                    idpIssuer: claims.issuer,
                    externalSubject: 'sub-1',
                },
            },
            create: { email: 'hr@example.test', displayName: 'HR One', role: 'member' },
        });
    });

    it('gives tenant admins the admin role', async () => {
        const f = fake(active);
        await expect(f.service.principal({ ...claims, isAdmin: true })).resolves.toMatchObject({
            role: 'admin',
        });
    });

    it.each([
        ['an unknown tenant', null],
        ['a suspended tenant', { status: 'suspended', deletedAt: null }],
        ['a deleted tenant', { status: 'active', deletedAt: new Date() }],
    ])('refuses %s', async (_name, tenant) => {
        await expect(fake(tenant).service.principal(claims)).rejects.toBeInstanceOf(
            UnauthorizedException,
        );
    });

    it('refuses a deactivated user', async () => {
        const f = fake(active);
        f.deactivated = true;
        await expect(f.service.principal(claims)).rejects.toBeInstanceOf(UnauthorizedException);
    });

    it('reuses a principal for a minute, then reads the database again', async () => {
        const f = fake(active);
        await f.service.principal(claims, 0);
        await f.service.principal(claims, 59_000);
        expect(f.upserts).toHaveLength(1);

        await f.service.principal(claims, 61_000);
        expect(f.upserts).toHaveLength(2);
    });

    it('does not reuse a principal across tenants or groups', async () => {
        const f = fake(active);
        await f.service.principal(claims, 0);
        await f.service.principal({ ...claims, tenantId: 'tenant-b' }, 0);
        await f.service.principal({ ...claims, groups: [] }, 0);
        expect(f.tenants).toEqual(['tenant-a', 'tenant-b', 'tenant-a']);
    });
});
