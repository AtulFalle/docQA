import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { type TenantGroup, type TenantUser } from '@docqa/contracts';
import { ElButton } from '@docqa/ui/button/button';
import { ElCard } from '@docqa/ui/card/card';
import { ElChip } from '@docqa/ui/chip/chip';
import { ElFormError } from '@docqa/ui/form-error/form-error';
import { ElInput } from '@docqa/ui/input/input';
import { ElLabel } from '@docqa/ui/label/label';
import { ElSlideToggle } from '@docqa/ui/slide-toggle/slide-toggle';
import { ElStack } from '@docqa/ui/stack/stack';
import { ElTable, ElTableCell, ElTableColumn } from '@docqa/ui/table/table';
import { AdminStore } from '../data/admin-store';
import { type GroupRow, GroupRowPipe, toGroupRow } from './group-row';

const MAX_NAME = 255;

/** One user in the members card, and whether they are in the selected group. */
interface MemberToggle {
    user: TenantUser;
    name: string;
    member: boolean;
}

/** Groups of the tenant: create, delete, and choose each group's members. */
@Component({
    selector: 'dq-groups-panel',
    changeDetection: ChangeDetectionStrategy.OnPush,
    imports: [
        ElButton,
        ElCard,
        ElChip,
        ElFormError,
        ElInput,
        ElLabel,
        ElSlideToggle,
        ElStack,
        ElTable,
        ElTableCell,
        ElTableColumn,
        GroupRowPipe,
    ],
    templateUrl: './groups-panel.html',
})
export class GroupsPanel {
    protected readonly store = inject(AdminStore);
    protected readonly newName = signal('');
    protected readonly touched = signal(false);
    private readonly selectedId = signal<string | null>(null);

    protected readonly rows = computed((): GroupRow[] => this.store.groups().map(toGroupRow));
    protected readonly nameError = computed((): string | null => {
        const name = this.newName().trim();
        if (!this.touched()) return null;
        if (!name) return 'Enter a group name.';
        if (name.length > MAX_NAME) return `Keep the name under ${MAX_NAME} characters.`;
        if (name.includes('/')) return 'Group names cannot contain "/".';
        return null;
    });
    /** The group whose members are shown; cleared when it no longer exists. */
    protected readonly selected = computed((): TenantGroup | undefined =>
        this.store.groups().find((g) => g.id === this.selectedId()),
    );
    protected readonly members = computed((): MemberToggle[] => {
        const group = this.selected();
        if (!group) return [];
        return this.store.users().map((user) => ({
            user,
            name: user.displayName ?? user.email ?? 'Unnamed user',
            member: user.groupIds.includes(group.id),
        }));
    });

    protected async create(): Promise<void> {
        this.touched.set(true);
        if (this.nameError() !== null) return;
        if (await this.store.createGroup(this.newName().trim())) {
            this.newName.set('');
            this.touched.set(false);
        }
    }

    protected select(row: GroupRow): void {
        this.selectedId.set(row.group.id);
    }

    protected remove(row: GroupRow): void {
        void this.store.deleteGroup(row.group);
    }

    protected setMember(toggle: MemberToggle, member: boolean): void {
        const group = this.selected();
        if (group && member !== toggle.member)
            void this.store.setMember(group, toggle.user, member);
    }
}
