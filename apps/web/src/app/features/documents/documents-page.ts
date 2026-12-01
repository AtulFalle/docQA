import { ChangeDetectionStrategy, Component, computed, effect, inject } from '@angular/core';
import { RouterLink } from '@angular/router';
import { ElAlert } from '@docqa/ui/alert/alert';
import { ElStack } from '@docqa/ui/stack/stack';
import { Auth } from '../../core/auth/auth';
import { DevSession } from '../../core/auth/dev-session';
import { AccessPanel } from './components/access-panel';
import { DocumentTable } from './components/document-table';
import { UploadPanel } from './components/upload-panel';
import { DocumentAccessStore } from './data/document-access-store';
import { DocumentList } from './data/document-list';
import { UploadQueue } from './data/upload-queue';

/**
 * Upload documents and follow their ingestion. Uploads run in this page's queue; the list
 * refreshes when one completes and while any document is still being processed.
 */
@Component({
    selector: 'dq-documents-page',
    changeDetection: ChangeDetectionStrategy.OnPush,
    imports: [AccessPanel, DocumentTable, ElAlert, ElStack, RouterLink, UploadPanel],
    providers: [DocumentAccessStore, DocumentList, UploadQueue],
    templateUrl: './documents-page.html',
    styleUrl: './documents-page.scss',
})
export class DocumentsPage {
    private readonly session = inject(DevSession);
    private readonly list = inject(DocumentList);
    private readonly queue = inject(UploadQueue);
    private readonly auth = inject(Auth);
    protected readonly hasUser = computed(
        (): boolean => this.auth.signedIn() || this.session.user() !== null,
    );

    constructor() {
        // Reload when the acting user changes or an upload completes.
        effect(() => {
            this.session.user();
            this.queue.completed();
            void this.list.refresh();
        });
    }
}
