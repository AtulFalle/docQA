import { Pipe, type PipeTransform } from '@angular/core';
import { type TenantUser } from '@docqa/contracts';

/** What one row of the users table shows, worked out once per load. */
export interface UserRow {
    kind: 'user';
    user: TenantUser;
    name: string;
    email: string;
    isAdmin: boolean;
    deactivated: boolean;
    groups: string;
}

export function toUserRow(user: TenantUser, groupNames: ReadonlyMap<string, string>): UserRow {
    const names = user.groupIds
        .map((id) => groupNames.get(id))
        .filter((n): n is string => n !== undefined)
        .sort();
    return {
        kind: 'user',
        user,
        name: user.displayName ?? user.email ?? 'Unnamed user',
        email: user.displayName ? (user.email ?? '') : '',
        isAdmin: user.role === 'admin',
        deactivated: user.deactivated,
        groups: names.join(', '),
    };
}

/** Narrows the table's untyped row (`object`) back to a `UserRow` in the template. */
@Pipe({ name: 'userRow' })
export class UserRowPipe implements PipeTransform {
    transform(value: object): UserRow | null {
        return 'kind' in value && value.kind === 'user' ? (value as UserRow) : null;
    }
}
