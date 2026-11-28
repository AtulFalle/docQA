import { type Id } from '../common/primitives.models';
import { type UserRole } from './access.models';

/**
 * A seeded user the web app can act as when the backend runs with AUTH_MODE=dev (local only).
 * Sent back as the `X-Docqa-Dev-User` header.
 */
export interface DevUser {
    subject: string;
    displayName: string;
    tenantId: Id;
    tenantName: string;
    role: UserRole;
    groups: string[];
}
