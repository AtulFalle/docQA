import { NotFoundException } from '@nestjs/common';
import { type ConfigService } from '@nestjs/config';
import { type Env } from '../config/env';
import { type PrismaService } from '../prisma/prisma.service';
import { aclPrincipals } from './principal';
import { DevUsersController } from './dev-users.controller';
import { DEV_ISSUER, DevUsersService } from './dev-users.service';

function service(
    user: unknown,
    users: unknown[] = [],
): { svc: DevUsersService; prisma: { user: Record<string, jest.Mock> } } {
    const prisma = {
        user: { findFirst: jest.fn(async () => user), findMany: jest.fn(async () => users) },
    };
    return { svc: new DevUsersService(prisma as unknown as PrismaService), prisma };
}

describe('DevUsersService', () => {
    it('builds a principal from the seeded user and their groups', async () => {
        const { svc, prisma } = service({
            id: 'u-1',
            tenantId: 't-1',
            role: 'admin',
            groupMemberships: [{ groupId: 'g-1' }],
        });
        expect(await svc.principal('u_hr_1')).toEqual({
            tenantId: 't-1',
            userId: 'u-1',
            role: 'admin',
            groupIds: ['g-1'],
        });
        expect(prisma.user.findFirst).toHaveBeenCalledWith(
            expect.objectContaining({
                where: { idpIssuer: DEV_ISSUER, externalSubject: 'u_hr_1', deactivatedAt: null },
            }),
        );
    });

    it('returns undefined for an unknown subject and treats odd roles as member', async () => {
        expect(await service(null).svc.principal('x')).toBeUndefined();
        const odd = service({ id: 'u', tenantId: 't', role: 'owner', groupMemberships: [] });
        expect((await odd.svc.principal('x'))?.role).toBe('member');
    });

    it('lists users with their tenant and sorted group names', async () => {
        const { svc } = service(null, [
            {
                externalSubject: 'u_hr_1',
                displayName: null,
                tenantId: 't-1',
                role: 'member',
                tenant: { name: 'tenant_demo' },
                groupMemberships: [{ group: { name: 'legal' } }, { group: { name: 'hr' } }],
            },
        ]);
        expect(await svc.list()).toEqual([
            {
                subject: 'u_hr_1',
                displayName: 'u_hr_1',
                tenantId: 't-1',
                tenantName: 'tenant_demo',
                role: 'member',
                groups: ['hr', 'legal'],
            },
        ]);
    });
});

describe('DevUsersController', () => {
    const config = (mode: string): ConfigService<Env, true> =>
        ({ get: () => mode }) as unknown as ConfigService<Env, true>;

    it('lists users only in dev mode', async () => {
        const { svc } = service(null, []);
        await expect(new DevUsersController(svc, config('dev')).list()).resolves.toEqual([]);
        await expect(new DevUsersController(svc, config('oidc')).list()).rejects.toBeInstanceOf(
            NotFoundException,
        );
    });
});

describe('aclPrincipals', () => {
    it('is tenant, user, then sorted groups', () => {
        expect(
            aclPrincipals({ tenantId: 't', userId: 'u', role: 'member', groupIds: ['b', 'a'] }),
        ).toEqual(['t', 'u:u', 'g:a', 'g:b']);
    });
});
