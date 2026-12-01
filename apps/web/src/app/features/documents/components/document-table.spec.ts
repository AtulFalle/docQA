import { HttpErrorResponse } from '@angular/common/http';
import { provideZonelessChangeDetection } from '@angular/core';
import { ComponentFixtureAutoDetect, TestBed } from '@angular/core/testing';
import { type DocumentSummary } from '@docqa/contracts';
import { of, throwError } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';
import { DocumentAccessStore } from '../data/document-access-store';
import { DocumentList } from '../data/document-list';
import { DocumentTable } from './document-table';

const leave: DocumentSummary = {
    id: 'd-1',
    title: 'leave.pdf',
    status: 'ready',
    sizeBytes: 2048,
    createdAt: '2026-12-01T10:00:00Z',
    canManageAccess: true,
};

async function render(client: Record<string, unknown>): Promise<HTMLElement> {
    TestBed.configureTestingModule({
        imports: [DocumentTable],
        providers: [
            provideZonelessChangeDetection(),
            { provide: ComponentFixtureAutoDetect, useValue: true },
            DocumentList,
            DocumentAccessStore,
            { provide: ApiClient, useValue: client },
        ],
    });
    const fixture = TestBed.createComponent(DocumentTable);
    await TestBed.inject(DocumentList).refresh();
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
}

function button(root: HTMLElement, label: string): HTMLButtonElement {
    const host = root.querySelector(`[aria-label="${label}"]`);
    const found = host?.tagName === 'BUTTON' ? host : host?.querySelector('button');
    if (!(found instanceof HTMLButtonElement)) throw new Error(`no button "${label}"`);
    return found;
}

describe('DocumentTable delete', () => {
    it('deletes only after confirmation, then reloads the list', async () => {
        const client = {
            documents: vi
                .fn()
                .mockReturnValueOnce(of({ items: [leave] }))
                .mockReturnValue(of({ items: [] })),
            deleteDocument: vi.fn(() => of(undefined)),
        };
        const root = await render(client);

        button(root, 'Delete leave.pdf').click();
        expect(client.deleteDocument).not.toHaveBeenCalled();
        await vi.waitFor(() => button(root, 'Confirm deleting leave.pdf').click());

        await vi.waitFor(() => expect(client.deleteDocument).toHaveBeenCalledWith('d-1'));
        await vi.waitFor(() => expect(client.documents).toHaveBeenCalledTimes(2));
    });

    it('says why a delete was refused', async () => {
        const refused = new HttpErrorResponse({
            status: 403,
            error: { message: "Only the document's managers can change who has access" },
        });
        const client = {
            documents: vi.fn(() => of({ items: [leave] })),
            deleteDocument: vi.fn(() => throwError(() => refused)),
        };
        const root = await render(client);

        button(root, 'Delete leave.pdf').click();
        await vi.waitFor(() => button(root, 'Confirm deleting leave.pdf').click());

        await vi.waitFor(() => expect(root.textContent).toContain('leave.pdf was not deleted'));
    });
});
