import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { type DocumentAccessEntry, PERMISSIONS, type Permission } from '@docqa/contracts';
import { ElAlert } from '@docqa/ui/alert/alert';
import { ElButton } from '@docqa/ui/button/button';
import { ElCard } from '@docqa/ui/card/card';
import { ElChip } from '@docqa/ui/chip/chip';
import { ElProgress } from '@docqa/ui/progress/progress';
import { ElStack } from '@docqa/ui/stack/stack';
import { DocumentAccessStore } from '../data/document-access-store';

/** One choice in the "who" picker: the whole tenant, a group or a user. */
export interface WhoOption {
    key: string;
    label: string;
    principalType: 'tenant' | 'group' | 'user';
    principalId?: string;
}

const TENANT_OPTION: WhoOption = {
    key: 'tenant',
    label: 'Everyone in the tenant',
    principalType: 'tenant',
};

export const PERMISSION_LABELS: Record<Permission, string> = {
    read: 'Can read',
    write: 'Can edit',
    admin: 'Can manage',
};

/** Who may access the selected document: current grants, and a form to add or change one. */
@Component({
    selector: 'dq-access-panel',
    changeDetection: ChangeDetectionStrategy.OnPush,
    imports: [ElAlert, ElButton, ElCard, ElChip, ElProgress, ElStack],
    templateUrl: './access-panel.html',
    styleUrl: './access-panel.scss',
})
export class AccessPanel {
    protected readonly store = inject(DocumentAccessStore);
    protected readonly permissions = PERMISSIONS;
    protected readonly labels = PERMISSION_LABELS;
    protected readonly whoKey = signal<string | null>(null);
    protected readonly permission = signal<Permission>('read');

    protected readonly options = computed((): WhoOption[] => {
        const { users, groups } = this.store.principals();
        return [
            TENANT_OPTION,
            ...groups.map((g) => ({
                key: `group:${g.id}`,
                label: `Group: ${g.name}`,
                principalType: 'group' as const,
                principalId: g.id,
            })),
            ...users.map((u) => ({
                key: `user:${u.id}`,
                label: u.name,
                principalType: 'user' as const,
                principalId: u.id,
            })),
        ];
    });
    protected readonly loadError = computed((): string => {
        const view = this.store.view();
        return view.kind === 'error' ? view.message : '';
    });
    protected readonly chosen = computed((): WhoOption | undefined =>
        this.options().find((o) => o.key === this.whoKey()),
    );

    protected choose(option: WhoOption): void {
        this.whoKey.set(this.whoKey() === option.key ? null : option.key);
    }

    protected async grant(): Promise<void> {
        const who = this.chosen();
        if (!who) return;
        const ok = await this.store.grant({
            principalType: who.principalType,
            ...(who.principalId ? { principalId: who.principalId } : {}),
            permission: this.permission(),
        });
        if (ok) this.whoKey.set(null);
    }

    protected revoke(entry: DocumentAccessEntry): void {
        void this.store.revoke(entry);
    }
}
