import { type Id, type IsoDateTime } from '../common/primitives.models';
import { type MembershipSource, type UserRole } from './access.models';

/** A user of the admin's tenant, as `GET /api/v1/admin/users` lists them. */
export interface TenantUser {
    id: Id;
    /** Shown instead of the name when there is none; absent after erasure. */
    email?: string;
    displayName?: string;
    role: UserRole;
    /** Deactivated users cannot sign in and see nothing. */
    deactivated: boolean;
    lastLoginAt?: IsoDateTime;
    /** Groups the user is a member of in docQA (not those that come only from Keycloak). */
    groupIds: Id[];
}

/** `GET /api/v1/admin/users` response: every user of the tenant, by name. */
export interface TenantUserList {
    items: TenantUser[];
}

/**
 * `PATCH /api/v1/admin/users/{id}`: change a user's role or deactivate them. Admins cannot
 * demote or deactivate themselves, so a tenant always keeps one admin.
 */
export interface UpdateTenantUserRequest {
    role?: UserRole;
    deactivated?: boolean;
}

/** A group of the admin's tenant. Document ACLs can grant access to a group. */
export interface TenantGroup {
    id: Id;
    name: string;
    /** `idp` groups mirror Keycloak groups of the same name. */
    source: MembershipSource;
    memberCount: number;
    createdAt: IsoDateTime;
}

/** `GET /api/v1/admin/groups` response: every group of the tenant, by name. */
export interface TenantGroupList {
    items: TenantGroup[];
}

/** `POST /api/v1/admin/groups`: create a local group. Names are unique in a tenant. */
export interface CreateGroupRequest {
    name: string;
}
