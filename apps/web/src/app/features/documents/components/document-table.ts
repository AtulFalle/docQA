import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { ElAlert } from '@docqa/ui/alert/alert';
import { ElButton } from '@docqa/ui/button/button';
import { ElChip } from '@docqa/ui/chip/chip';
import { ElStack } from '@docqa/ui/stack/stack';
import { ElTable, ElTableCell, ElTableColumn } from '@docqa/ui/table/table';
import { DocumentAccessStore } from '../data/document-access-store';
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

    protected refresh(): void {
        void this.list.refresh();
    }

    protected loadMore(): void {
        void this.list.loadMore();
    }
}
