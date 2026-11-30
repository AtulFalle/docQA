import { DestroyRef, Injectable, computed, inject, signal } from '@angular/core';
import { type DocumentSummary } from '@docqa/contracts';
import { firstValueFrom } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';
import { needsRefresh } from '../documents.utils';
import { describeError } from './upload.utils';

/** How often the list refreshes while a document is still being processed. */
export const REFRESH_MS = 3000;

export type DocumentListState =
    | { kind: 'loading' }
    | { kind: 'loaded'; items: DocumentSummary[]; nextCursor?: string }
    | { kind: 'error'; message: string };

/**
 * The user's documents, newest first. Refreshes itself every few seconds while any document
 * is still pending or processing, and stops when everything is settled.
 */
@Injectable()
export class DocumentList {
    private readonly api = inject(ApiClient);
    private readonly state = signal<DocumentListState>({ kind: 'loading' });
    private timer: ReturnType<typeof setTimeout> | undefined;

    readonly view = this.state.asReadonly();
    readonly items = computed((): DocumentSummary[] => {
        const s = this.state();
        return s.kind === 'loaded' ? s.items : [];
    });
    readonly hasMore = computed((): boolean => {
        const s = this.state();
        return s.kind === 'loaded' && s.nextCursor !== undefined;
    });

    constructor() {
        inject(DestroyRef).onDestroy(() => clearTimeout(this.timer));
    }

    /** Reloads the first page. */
    async refresh(): Promise<void> {
        clearTimeout(this.timer);
        try {
            const page = await firstValueFrom(this.api.documents());
            this.state.set({ kind: 'loaded', items: page.items, nextCursor: page.nextCursor });
            if (needsRefresh(page.items))
                this.timer = setTimeout(() => void this.refresh(), REFRESH_MS);
        } catch (err) {
            this.state.set({ kind: 'error', message: describeError(err).message });
        }
    }

    /** Appends the next page. */
    async loadMore(): Promise<void> {
        const current = this.state();
        if (current.kind !== 'loaded' || current.nextCursor === undefined) return;
        try {
            const page = await firstValueFrom(this.api.documents(current.nextCursor));
            this.state.set({
                kind: 'loaded',
                items: [...current.items, ...page.items],
                nextCursor: page.nextCursor,
            });
        } catch (err) {
            this.state.set({ kind: 'error', message: describeError(err).message });
        }
    }
}
