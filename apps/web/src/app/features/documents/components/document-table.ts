import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';
import { ElAlert } from '@docqa/ui/alert/alert';
import { ElButton } from '@docqa/ui/button/button';
import { ElChip } from '@docqa/ui/chip/chip';
import { ElStack } from '@docqa/ui/stack/stack';
import { ElTable, ElTableCell, ElTableColumn } from '@docqa/ui/table/table';
import { accessErrorMessage, DocumentAccessStore } from '../data/document-access-store';
import { DocumentList } from '../data/document-list';
import { type DocumentRow, DocumentRowPipe, toDocumentRow } from './document-row';

/** The user's documents with their ingestion status, refreshing while any is in progress. */
@Component({
    selector: 'dq-document-table',
    changeDetection: ChangeDetectionStrategy.OnPush,
    imports: [
        DatePipe,
        DocumentRowPipe,
        ElAlert,
        ElButton,
        ElChip,
        ElStack,
        ElTable,
        ElTableCell,
        ElTableColumn,
    ],
    templateUrl: './document-table.html',
})
export class DocumentTable {
    protected readonly list = inject(DocumentList);
    private readonly access = inject(DocumentAccessStore);
    private readonly api = inject(ApiClient);
    /** The row waiting for "Confirm delete", and the one being deleted. */
    protected readonly confirming = signal<string | null>(null);
    protected readonly deleting = signal<string | null>(null);
    protected readonly deleteError = signal<string | null>(null);
    protected readonly rows = computed((): DocumentRow[] => this.list.items().map(toDocumentRow));
    protected readonly loading = computed((): boolean => this.list.view().kind === 'loading');
    protected readonly error = computed((): string | null => {
        const view = this.list.view();
        return view.kind === 'error' ? view.message : null;
    });
    protected readonly empty = computed(
        (): boolean => this.list.view().kind === 'loaded' && this.rows().length === 0,
    );

    protected manageAccess(row: DocumentRow): void {
        void this.access.open({ id: row.id, title: row.title });
    }

    protected askDelete(row: DocumentRow): void {
        this.deleteError.set(null);
        this.confirming.set(row.id);
    }

    protected cancelDelete(): void {
        this.confirming.set(null);
    }

    protected async confirmDelete(row: DocumentRow): Promise<void> {
        this.deleting.set(row.id);
        try {
            await firstValueFrom(this.api.deleteDocument(row.id), { defaultValue: undefined });
            if (this.access.target()?.id === row.id) this.access.close();
        } catch (err) {
            this.deleteError.set(`${row.title} was not deleted: ${accessErrorMessage(err)}`);
        } finally {
            this.confirming.set(null);
            this.deleting.set(null);
            await this.list.refresh();
        }
    }

    protected refresh(): void {
        void this.list.refresh();
    }

    protected loadMore(): void {
        void this.list.loadMore();
    }
}
