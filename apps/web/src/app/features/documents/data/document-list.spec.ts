import { HttpErrorResponse } from '@angular/common/http';
import { TestBed } from '@angular/core/testing';
import { type DocumentPage, type DocumentSummary } from '@docqa/contracts';
import { of, throwError } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';
import { DocumentList, REFRESH_MS } from './document-list';

function doc(id: string, status: DocumentSummary['status']): DocumentSummary {
    return { id, title: `${id}.pdf`, status, sizeBytes: 1, createdAt: '2026-11-30T00:00:00Z' };
}

function setup(...pages: DocumentPage[]) {
    const documents = vi.fn();
    for (const page of pages) documents.mockReturnValueOnce(of(page));
    TestBed.configureTestingModule({
        providers: [DocumentList, { provide: ApiClient, useValue: { documents } }],
    });
    return { documents, list: TestBed.inject(DocumentList) };
}

describe('DocumentList', () => {
    afterEach(() => vi.useRealTimers());

    it('loads the first page', async () => {
        const { list } = setup({ items: [doc('a', 'ready')] });

        await list.refresh();

        expect(list.items().map((d) => d.id)).toEqual(['a']);
        expect(list.hasMore()).toBe(false);
    });

    it('refreshes on its own while a document is processing, then stops', async () => {
        vi.useFakeTimers();
        const { documents, list } = setup(
            { items: [doc('a', 'processing')] },
            { items: [doc('a', 'ready')] },
        );

        await list.refresh();
        await vi.advanceTimersByTimeAsync(REFRESH_MS);
        await vi.advanceTimersByTimeAsync(REFRESH_MS * 3);

        expect(documents).toHaveBeenCalledTimes(2);
        expect(list.items()[0]?.status).toBe('ready');
    });

    it('appends the next page', async () => {
        const { documents, list } = setup(
            { items: [doc('b', 'ready')], nextCursor: 'b' },
            { items: [doc('a', 'ready')] },
        );

        await list.refresh();
        expect(list.hasMore()).toBe(true);
        await list.loadMore();

        expect(documents).toHaveBeenLastCalledWith('b');
        expect(list.items().map((d) => d.id)).toEqual(['b', 'a']);
        expect(list.hasMore()).toBe(false);
    });

    it('shows an error when the list cannot load', async () => {
        const { documents, list } = setup();
        documents.mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 0 })));

        await list.refresh();

        expect(list.view()).toEqual({ kind: 'error', message: 'The server could not be reached' });
    });
});
