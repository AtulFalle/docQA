import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { of } from 'rxjs';
import { ApiClient } from '../../core/api/api-client';
import { DevSession } from '../../core/auth/dev-session';
import { DocumentsPage } from './documents-page';

async function render(user: string | null) {
    const api = {
        documents: vi.fn(() =>
            of({
                items: [
                    {
                        id: 'd-1',
                        title: 'leave-policy.pdf',
                        status: 'processing',
                        sizeBytes: 2048,
                        createdAt: '2026-11-30T10:00:00Z',
                        job: {
                            id: 'j-1',
                            status: 'running',
                            step: 'extract',
                            progressCurrent: 3,
                            progressTotal: 10,
                        },
                    },
                ],
            }),
        ),
    };
    TestBed.configureTestingModule({
        imports: [DocumentsPage],
        providers: [
            provideZonelessChangeDetection(),
            provideRouter([]),
            { provide: ApiClient, useValue: api },
            { provide: DevSession, useValue: { user: signal(user) } },
        ],
    });
    const fixture = TestBed.createComponent(DocumentsPage);
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.whenStable();
    return { api, el: fixture.nativeElement as HTMLElement };
}

describe('DocumentsPage', () => {
    afterEach(() => TestBed.resetTestingModule());

    it('asks for a user before showing uploads', async () => {
        const { el } = await render(null);

        expect(el.querySelector('el-alert')?.textContent).toContain('Ask page');
        expect(el.querySelector('dq-upload-panel')).toBeNull();
    });

    it("shows the upload area and the user's documents with their progress", async () => {
        const { api, el } = await render('u_hr_1');

        expect(api.documents).toHaveBeenCalled();
        expect(el.querySelector('el-file-upload')).not.toBeNull();
        expect(el.querySelector('#share-with-tenant, el-slide-toggle')).not.toBeNull();
        const text = el.querySelector('dq-document-table')?.textContent ?? '';
        expect(text).toContain('leave-policy.pdf');
        expect(text).toContain('Processing');
        expect(text).toContain('extract 3 / 10');
    });
});
