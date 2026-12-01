import { type Principal } from '../auth/principal';
import { currentRequestContext } from '../common/request-context';
import { type Prisma } from '../generated/prisma/client';

/** One admin change, as the audit log records it. Ids and field names only, never content. */
export interface AuditEntry {
    action: string;
    resourceType: string;
    resourceId: string;
    details?: Prisma.InputJsonObject;
}

/** Writes the audit row in the same transaction as the change, so neither lands alone. */
export async function audit(
    tx: Prisma.TransactionClient,
    principal: Principal,
    entry: AuditEntry,
): Promise<void> {
    await tx.auditLog.create({
        data: {
            tenantId: principal.tenantId,
            actorType: 'user',
            actorUserId: principal.userId,
            action: entry.action,
            resourceType: entry.resourceType,
            resourceId: entry.resourceId,
            requestId: currentRequestContext()?.requestId,
            details: entry.details ?? {},
        },
    });
}
