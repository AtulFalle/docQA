import { ChangeDetectionStrategy, Component, inject, type OnInit } from '@angular/core';
import { ElAlert } from '@docqa/ui/alert/alert';
import { ElProgress } from '@docqa/ui/progress/progress';
import { ElStack } from '@docqa/ui/stack/stack';
import { GroupsPanel } from './components/groups-panel';
import { UsersTable } from './components/users-table';
import { AdminStore } from './data/admin-store';

/** Tenant administration: users and groups. Tenant admins only (the backend enforces it). */
@Component({
    selector: 'dq-admin-page',
    changeDetection: ChangeDetectionStrategy.OnPush,
    imports: [ElAlert, ElProgress, ElStack, GroupsPanel, UsersTable],
    providers: [AdminStore],
    templateUrl: './admin-page.html',
})
export class AdminPage implements OnInit {
    protected readonly store = inject(AdminStore);

    ngOnInit(): void {
        void this.store.load();
    }
}
