import { Pipe, type PipeTransform } from '@angular/core';
import { type TenantGroup } from '@docqa/contracts';

/** What one row of the groups table shows. */
export interface GroupRow {
    kind: 'group';
    group: TenantGroup;
    name: string;
    fromKeycloak: boolean;
    members: number;
}

export function toGroupRow(group: TenantGroup): GroupRow {
    return {
        kind: 'group',
        group,
        name: group.name,
        fromKeycloak: group.source === 'idp',
        members: group.memberCount,
    };
}

/** Narrows the table's untyped row (`object`) back to a `GroupRow` in the template. */
@Pipe({ name: 'groupRow' })
export class GroupRowPipe implements PipeTransform {
    transform(value: object): GroupRow | null {
        return 'kind' in value && value.kind === 'group' ? (value as GroupRow) : null;
    }
}
