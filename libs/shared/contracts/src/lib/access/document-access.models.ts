import { type Id } from '../common/primitives.models';
import { type Permission, type PrincipalType } from './access.models';

/** One grant on a document: who it is for and what it allows. */
export interface DocumentAccessEntry {
    id: Id;
    principalType: PrincipalType;
    /** The user or group id; absent for the tenant-wide grant. */
    principalId?: Id;
    /** The user's or group's name, or "Everyone in the tenant". */
    principalName: string;
    permission: Permission;
}

/**
 * `GET /api/v1/documents/{id}/access`: every grant on a document. Only the document's managers
 * (tenant admins and holders of an `admin` grant) may read or change it.
 */
export interface DocumentAccess {
    documentId: Id;
    entries: DocumentAccessEntry[];
}

/**
 * `PUT /api/v1/documents/{id}/access`: grant a permission, replacing the principal's earlier
 * grant on this document. `principalId` is required for users and groups, absent for the tenant.
 * A document always keeps at least one `admin` grant.
 */
export interface GrantDocumentAccessRequest {
    principalType: PrincipalType;
    principalId?: Id;
    permission: Permission;
}

/** A user or group that access can be granted to. */
export interface AccessPrincipalOption {
    id: Id;
    name: string;
}

/** `GET /api/v1/access/principals`: the active users and the groups of your tenant, by name. */
export interface AccessPrincipals {
    users: AccessPrincipalOption[];
    groups: AccessPrincipalOption[];
}
