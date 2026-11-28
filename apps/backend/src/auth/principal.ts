import { type UserRole } from '@docqa/contracts';

/** The authenticated user a request acts for, inside one tenant. */
export interface Principal {
    tenantId: string;
    userId: string;
    role: UserRole;
    groupIds: string[];
}

/** The ACL principal set stored on a query (ADR 0006): tenant, user, then sorted groups. */
export function aclPrincipals(principal: Principal): string[] {
    const groups = [...principal.groupIds].sort().map((id) => `g:${id}`);
    return ['t', `u:${principal.userId}`, ...groups];
}

/** The request property the auth guard sets. */
export interface RequestWithPrincipal {
    headers: Record<string, string | string[] | undefined>;
    principal?: Principal;
}
