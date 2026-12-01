import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { ElButton } from '@docqa/ui/button/button';
import { ElChip } from '@docqa/ui/chip/chip';
import { ElStack } from '@docqa/ui/stack/stack';
import { ElTable, ElTableCell, ElTableColumn } from '@docqa/ui/table/table';
import { AdminStore } from '../data/admin-store';
import { type UserRow, UserRowPipe, toUserRow } from './user-row';

/** The tenant's users: role, status and groups, with role and activation changes. */
@Component({
    selector: 'dq-users-table',
    changeDetection: ChangeDetectionStrategy.OnPush,
    imports: [ElButton, ElChip, ElStack, ElTable, ElTableCell, ElTableColumn, UserRowPipe],
    templateUrl: './users-table.html',
})
export class UsersTable {
    protected readonly store = inject(AdminStore);
    protected readonly rows = computed((): UserRow[] =>
        this.store.users().map((u) => toUserRow(u, this.store.groupNames())),
    );

    protected toggleRole(row: UserRow): void {
        void this.store.setRole(row.user, row.isAdmin ? 'member' : 'admin');
    }

    protected toggleActive(row: UserRow): void {
        void this.store.setDeactivated(row.user, !row.deactivated);
    }
}
