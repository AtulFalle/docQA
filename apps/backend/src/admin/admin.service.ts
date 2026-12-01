import {
    BadRequestException,
    ConflictException,
    Injectable,
    NotFoundException,
} from '@nestjs/common';
import {
    type CreateGroupRequest,
    type MembershipSource,
    type TenantGroup,
    type TenantGroupList,
    type TenantUser,
    type TenantUserList,
    type UpdateTenantUserRequest,
    type UserRole,
} from '@docqa/contracts';
import { type Principal } from '../auth/principal';
import { Prisma } from '../generated/prisma/client';
import { PrismaService } from '../prisma/prisma.service';
import { audit } from './audit';

const USER_SELECT = {
    id: true,
    email: true,
    displayName: true,
    role: true,
    deactivatedAt: true,
    lastLoginAt: true,
    groupMemberships: { select: { groupId: true } },
} satisfies Prisma.UserSelect;

const GROUP_SELECT = {
    id: true,
    name: true,
    source: true,
    createdAt: true,
    _count: { select: { memberships: true } },
} satisfies Prisma.GroupSelect;

type UserRow = Prisma.UserGetPayload<{ select: typeof USER_SELECT }>;
type GroupRow = Prisma.GroupGetPayload<{ select: typeof GROUP_SELECT }>;

/**
 * Tenant administration: users, groups and memberships. Every call runs in the admin's tenant
 * (RLS plus an explicit tenant predicate), and every change writes an audit entry in the same
 * transaction. Admins cannot demote or deactivate themselves.
 */
@Injectable()
export class AdminService {
    constructor(private readonly prisma: PrismaService) {}

    listUsers(principal: Principal): Promise<TenantUserList> {
        return this.tx(principal, async (tx) => {
            const rows = await tx.user.findMany({
                where: { tenantId: principal.tenantId, erasedAt: null },
                orderBy: [{ displayName: 'asc' }, { email: 'asc' }, { id: 'asc' }],
                select: USER_SELECT,
            });
            return { items: rows.map(toUser) };
        });
    }

    async updateUser(
        principal: Principal,
        userId: string,
        body: UpdateTenantUserRequest,
    ): Promise<TenantUser> {
        if (userId === principal.userId && (body.role === 'member' || body.deactivated)) {
            throw new BadRequestException('You cannot demote or deactivate yourself');
        }
        return this.tx(principal, async (tx) => {
            await this.requireUser(tx, principal, userId);
            const data: Prisma.UserUpdateInput = {};
            if (body.role !== undefined) data.role = body.role;
            if (body.deactivated !== undefined) {
                data.deactivatedAt = body.deactivated ? new Date() : null;
            }
            const row = await tx.user.update({ where: { id: userId }, data, select: USER_SELECT });
            await audit(tx, principal, {
                action: 'user.update',
                resourceType: 'user',
                resourceId: userId,
                details: { fields: Object.keys(body) },
            });
            return toUser(row);
        });
    }

    listGroups(principal: Principal): Promise<TenantGroupList> {
        return this.tx(principal, async (tx) => {
            const rows = await tx.group.findMany({
                where: { tenantId: principal.tenantId },
                orderBy: [{ name: 'asc' }],
                select: GROUP_SELECT,
            });
            return { items: rows.map(toGroup) };
        });
    }

    async createGroup(principal: Principal, body: CreateGroupRequest): Promise<TenantGroup> {
        try {
            return await this.tx(principal, async (tx) => {
                const row = await tx.group.create({
                    data: { tenantId: principal.tenantId, name: body.name },
                    select: GROUP_SELECT,
                });
                await audit(tx, principal, {
                    action: 'group.create',
                    resourceType: 'group',
                    resourceId: row.id,
                });
                return toGroup(row);
            });
        } catch (err) {
            if (isUniqueViolation(err)) {
                throw new ConflictException(`A group named "${body.name}" already exists`);
            }
            throw err;
        }
    }

    deleteGroup(principal: Principal, groupId: string): Promise<void> {
        return this.tx(principal, async (tx) => {
            await this.requireGroup(tx, principal, groupId);
            await tx.group.delete({ where: { id: groupId } });
            await audit(tx, principal, {
                action: 'group.delete',
                resourceType: 'group',
                resourceId: groupId,
            });
        });
    }

    addMember(principal: Principal, groupId: string, userId: string): Promise<void> {
        return this.tx(principal, async (tx) => {
            await this.requireGroup(tx, principal, groupId);
            await this.requireUser(tx, principal, userId);
            const key = { tenantId: principal.tenantId, groupId, userId };
            const existing = await tx.groupMembership.findUnique({
                where: { tenantId_groupId_userId: key },
            });
            if (existing) return; // PUT is idempotent: no second audit entry
            await tx.groupMembership.create({ data: key });
            await audit(tx, principal, {
                action: 'group.member.add',
                resourceType: 'group',
                resourceId: groupId,
                details: { userId },
            });
        });
    }

    removeMember(principal: Principal, groupId: string, userId: string): Promise<void> {
        return this.tx(principal, async (tx) => {
            const { count } = await tx.groupMembership.deleteMany({
                where: { tenantId: principal.tenantId, groupId, userId },
            });
            if (count === 0) throw new NotFoundException('No such member of this group');
            await audit(tx, principal, {
                action: 'group.member.remove',
                resourceType: 'group',
                resourceId: groupId,
                details: { userId },
            });
        });
    }

    private tx<T>(
        principal: Principal,
        fn: (tx: Prisma.TransactionClient) => Promise<T>,
    ): Promise<T> {
        return this.prisma.withTenant(principal.tenantId, fn, { userId: principal.userId });
    }

    private async requireUser(
        tx: Prisma.TransactionClient,
        principal: Principal,
        userId: string,
    ): Promise<void> {
        const user = await tx.user.findFirst({
            where: { id: userId, tenantId: principal.tenantId, erasedAt: null },
            select: { id: true },
        });
        if (!user) throw new NotFoundException('No such user in your tenant');
    }

    private async requireGroup(
        tx: Prisma.TransactionClient,
        principal: Principal,
        groupId: string,
    ): Promise<void> {
        const group = await tx.group.findFirst({
            where: { id: groupId, tenantId: principal.tenantId },
            select: { id: true },
        });
        if (!group) throw new NotFoundException('No such group in your tenant');
    }
}

function toUser(row: UserRow): TenantUser {
    return {
        id: row.id,
        email: row.email ?? undefined,
        displayName: row.displayName ?? undefined,
        role: (row.role === 'admin' ? 'admin' : 'member') satisfies UserRole,
        deactivated: row.deactivatedAt !== null,
        lastLoginAt: row.lastLoginAt?.toISOString(),
        groupIds: row.groupMemberships.map((m) => m.groupId).sort(),
    };
}

function toGroup(row: GroupRow): TenantGroup {
    return {
        id: row.id,
        name: row.name,
        source: (row.source === 'idp' ? 'idp' : 'local') satisfies MembershipSource,
        memberCount: row._count.memberships,
        createdAt: row.createdAt.toISOString(),
    };
}

function isUniqueViolation(err: unknown): boolean {
    return err instanceof Prisma.PrismaClientKnownRequestError && err.code === 'P2002';
}
