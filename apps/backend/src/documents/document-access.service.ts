import {
    BadRequestException,
    ConflictException,
    ForbiddenException,
    Injectable,
    NotFoundException,
} from '@nestjs/common';
import {
    type AccessPrincipals,
    type DocumentAccess,
    type DocumentAccessEntry,
    type GrantDocumentAccessRequest,
    type Permission,
    type PrincipalType,
} from '@docqa/contracts';
import { audit } from '../admin/audit';
import { type Principal } from '../auth/principal';
import { type Prisma } from '../generated/prisma/client';
import { PrismaService } from '../prisma/prisma.service';

type Tx = Prisma.TransactionClient;

export const TENANT_NAME = 'Everyone in the tenant';
/** Same as uploads: someone is waiting for the change to apply to search. */
const SYNC_PRIORITY = 100;

const ACL_SELECT = {
    id: true,
    principalType: true,
    userId: true,
    groupId: true,
    permission: true,
    user: { select: { displayName: true, email: true } },
    group: { select: { name: true } },
} satisfies Prisma.DocumentAclSelect;

type AclRow = Prisma.DocumentAclGetPayload<{ select: typeof ACL_SELECT }>;

/**
 * Who may read, edit or manage a document. Its managers (tenant admins and holders of an
 * `admin` grant, per `accessible_document_ids`) may list and change the grants; anyone else gets
 * 404 if they cannot read the document and 403 if they can. Each change writes an audit entry,
 * bumps the document's `acl_revision`, queues a `permission_sync` job for the vector index, and
 * must leave at least one `admin` grant.
 */
@Injectable()
export class DocumentAccessService {
    constructor(private readonly prisma: PrismaService) {}

    get(principal: Principal, documentId: string): Promise<DocumentAccess> {
        return this.tx(principal, async (tx) => {
            await requireManager(tx, principal, documentId);
            return access(tx, documentId);
        });
    }

    async grant(
        principal: Principal,
        documentId: string,
        body: GrantDocumentAccessRequest,
    ): Promise<DocumentAccess> {
        const target = principalKey(body.principalType, body.principalId);
        return this.tx(principal, async (tx) => {
            await requireManager(tx, principal, documentId);
            await requirePrincipal(tx, principal.tenantId, body.principalType, target);
            const existing = await tx.documentAcl.findFirst({
                where: { documentId, principalType: body.principalType, ...target },
                select: { id: true },
            });
            if (existing) {
                await tx.documentAcl.update({
                    where: { id: existing.id },
                    data: { permission: body.permission, grantedBy: principal.userId },
                });
            } else {
                await tx.documentAcl.create({
                    data: {
                        tenantId: principal.tenantId,
                        documentId,
                        principalType: body.principalType,
                        ...target,
                        permission: body.permission,
                        grantedBy: principal.userId,
                    },
                });
            }
            await changed(tx, principal, documentId, 'document.access.grant', {
                principalType: body.principalType,
                principalId: body.principalId ?? null,
                permission: body.permission,
            });
            return access(tx, documentId);
        });
    }

    revoke(principal: Principal, documentId: string, entryId: string): Promise<void> {
        return this.tx(principal, async (tx) => {
            await requireManager(tx, principal, documentId);
            const { count } = await tx.documentAcl.deleteMany({
                where: { id: entryId, documentId },
            });
            if (count === 0) throw new NotFoundException('No such grant on this document');
            await changed(tx, principal, documentId, 'document.access.revoke', { entryId });
        });
    }

    /** Active users and groups of the tenant, for choosing whom to grant access to. */
    principals(principal: Principal): Promise<AccessPrincipals> {
        return this.tx(principal, async (tx) => {
            const [users, groups] = await Promise.all([
                tx.user.findMany({
                    where: { tenantId: principal.tenantId, deactivatedAt: null, erasedAt: null },
                    select: { id: true, displayName: true, email: true },
                }),
                tx.group.findMany({
                    where: { tenantId: principal.tenantId },
                    orderBy: { name: 'asc' },
                    select: { id: true, name: true },
                }),
            ]);
            return {
                users: users
                    .map((u) => ({ id: u.id, name: userName(u) }))
                    .sort((a, b) => a.name.localeCompare(b.name)),
                groups,
            };
        });
    }

    private tx<T>(principal: Principal, fn: (tx: Tx) => Promise<T>): Promise<T> {
        return this.prisma.withTenant(principal.tenantId, fn, { userId: principal.userId });
    }
}

/** The grant's id columns: user or group id, or neither for the tenant-wide grant. */
function principalKey(
    type: PrincipalType,
    principalId: string | undefined,
): { userId: string | null; groupId: string | null } {
    if (type === 'tenant') {
        if (principalId) throw new BadRequestException('The tenant grant takes no principalId');
        return { userId: null, groupId: null };
    }
    if (!principalId) throw new BadRequestException(`A ${type} grant needs principalId`);
    return type === 'user'
        ? { userId: principalId, groupId: null }
        : { userId: null, groupId: principalId };
}

/** 404 unless the principal can read the document, 403 unless they may also manage it. */
export async function requireManager(
    tx: Tx,
    principal: Principal,
    documentId: string,
): Promise<void> {
    const rows = await tx.$queryRaw<{ readable: boolean; manager: boolean }[]>`
        SELECT
            EXISTS (SELECT 1 FROM accessible_document_ids(${principal.userId}::uuid, 'read',
                ARRAY[${documentId}::uuid])) AS readable,
            EXISTS (SELECT 1 FROM accessible_document_ids(${principal.userId}::uuid, 'admin',
                ARRAY[${documentId}::uuid])) AS manager`;
    const row = rows[0];
    if (!row?.readable) throw new NotFoundException('Document not found');
    if (!row.manager) {
        throw new ForbiddenException("Only the document's managers can change who has access");
    }
}

async function requirePrincipal(
    tx: Tx,
    tenantId: string,
    type: PrincipalType,
    key: { userId: string | null; groupId: string | null },
): Promise<void> {
    if (type === 'user' && key.userId) {
        const user = await tx.user.findFirst({
            where: { id: key.userId, tenantId, deactivatedAt: null, erasedAt: null },
            select: { id: true },
        });
        if (!user) throw new NotFoundException('No such active user in your tenant');
    }
    if (type === 'group' && key.groupId) {
        const group = await tx.group.findFirst({
            where: { id: key.groupId, tenantId },
            select: { id: true },
        });
        if (!group) throw new NotFoundException('No such group in your tenant');
    }
}

async function changed(
    tx: Tx,
    principal: Principal,
    documentId: string,
    action: string,
    details: Prisma.InputJsonObject,
): Promise<void> {
    const admins = await tx.documentAcl.count({ where: { documentId, permission: 'admin' } });
    if (admins === 0) {
        throw new ConflictException('A document needs at least one admin grant');
    }
    await tx.document.update({
        where: { id: documentId },
        data: { aclRevision: { increment: 1 } },
    });
    await queueSync(tx, principal, documentId);
    await audit(tx, principal, {
        action,
        resourceType: 'document',
        resourceId: documentId,
        details,
    });
}

/**
 * Queues a `permission_sync` job so the worker copies the new grants onto the document's
 * vectors. A job still queued reads the grants when it runs, so it covers this change too; a
 * running one may already have read them, so it does not.
 */
async function queueSync(tx: Tx, principal: Principal, documentId: string): Promise<void> {
    const queued = await tx.job.findFirst({
        where: { documentId, kind: 'permission_sync', status: 'queued' },
        select: { id: true },
    });
    if (queued) return;
    await tx.job.create({
        data: {
            tenantId: principal.tenantId,
            kind: 'permission_sync',
            priority: SYNC_PRIORITY,
            documentId,
            createdBy: principal.userId,
        },
    });
}

async function access(tx: Tx, documentId: string): Promise<DocumentAccess> {
    const rows = await tx.documentAcl.findMany({
        where: { documentId },
        orderBy: [{ principalType: 'desc' }, { createdAt: 'asc' }],
        select: ACL_SELECT,
    });
    return { documentId, entries: rows.map(toEntry) };
}

function toEntry(row: AclRow): DocumentAccessEntry {
    const type = asPrincipalType(row.principalType);
    const principalId = row.userId ?? row.groupId ?? undefined;
    const name =
        type === 'tenant'
            ? TENANT_NAME
            : type === 'group'
              ? (row.group?.name ?? 'Deleted group')
              : row.user
                ? userName(row.user)
                : 'Deleted user';
    return {
        id: row.id,
        principalType: type,
        principalId,
        principalName: name,
        permission: asPermission(row.permission),
    };
}

function userName(user: { displayName: string | null; email: string | null }): string {
    return user.displayName ?? user.email ?? 'Unnamed user';
}

function asPrincipalType(value: string): PrincipalType {
    return value === 'user' || value === 'group' ? value : 'tenant';
}

function asPermission(value: string): Permission {
    return value === 'write' || value === 'admin' ? value : 'read';
}
