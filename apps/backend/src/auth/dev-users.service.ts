import { Injectable } from '@nestjs/common';
import { type DevUser, USER_ROLES, type UserRole } from '@docqa/contracts';
import { PrismaService } from '../prisma/prisma.service';
import { type Principal } from './principal';

/** Issuer of the users `make seed` writes (docqa_ai_api.seed.DEV_ISSUER). */
export const DEV_ISSUER = 'docqa-dev';

function asRole(role: string): UserRole {
    return (USER_ROLES as readonly string[]).includes(role) ? (role as UserRole) : 'member';
}

/**
 * Seeded users for AUTH_MODE=dev. The lookup crosses tenants (there is no tenant before
 * sign-in), which only works with the local database owner; that is why dev auth is local only.
 */
@Injectable()
export class DevUsersService {
    constructor(private readonly prisma: PrismaService) {}

    /** The principal of the seeded user with this subject, or undefined. */
    async principal(subject: string): Promise<Principal | undefined> {
        const user = await this.prisma.user.findFirst({
            where: { idpIssuer: DEV_ISSUER, externalSubject: subject, deactivatedAt: null },
            select: {
                id: true,
                tenantId: true,
                role: true,
                groupMemberships: { select: { groupId: true } },
            },
        });
        if (!user) return undefined;
        return {
            tenantId: user.tenantId,
            userId: user.id,
            role: asRole(user.role),
            groupIds: user.groupMemberships.map((m) => m.groupId),
        };
    }

    /** Every seeded user, for the web app's user picker. */
    async list(): Promise<DevUser[]> {
        const users = await this.prisma.user.findMany({
            where: { idpIssuer: DEV_ISSUER, deactivatedAt: null },
            orderBy: [{ tenantId: 'asc' }, { externalSubject: 'asc' }],
            select: {
                externalSubject: true,
                displayName: true,
                tenantId: true,
                role: true,
                tenant: { select: { name: true } },
                groupMemberships: { select: { group: { select: { name: true } } } },
            },
        });
        return users.map((user) => ({
            subject: user.externalSubject,
            displayName: user.displayName ?? user.externalSubject,
            tenantId: user.tenantId,
            tenantName: user.tenant.name,
            role: asRole(user.role),
            groups: user.groupMemberships.map((m) => m.group.name).sort(),
        }));
    }
}
