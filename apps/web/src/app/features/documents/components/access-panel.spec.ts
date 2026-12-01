import { HttpErrorResponse } from '@angular/common/http';
import { provideZonelessChangeDetection } from '@angular/core';
import { ComponentFixtureAutoDetect, TestBed } from '@angular/core/testing';
import { type DocumentAccess } from '@docqa/contracts';
import { of, throwError } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';
import { DocumentAccessStore } from '../data/document-access-store';
import { AccessPanel } from './access-panel';

const access: DocumentAccess = {
    documentId: 'd-1',
    entries: [
        {
            id: 'acl-1',
            principalType: 'user',
            principalId: 'u-1',
            principalName: 'Priya',
            permission: 'admin',
        },
    ],
};

function api(overrides: Record<string, unknown> = {}): Record<string, ReturnType<typeof vi.fn>> {
    return {
        documentAccess: vi.fn(() => of(access)),
        accessPrincipals: vi.fn(() =>
            of({ users: [{ id: 'u-1', name: 'Priya' }], groups: [{ id: 'g-1', name: 'hr' }] }),
        ),
        grantDocumentAccess: vi.fn(() => of(access)),
        revokeDocumentAccess: vi.fn(() => of(undefined)),
        ...overrides,
    };
}

async function open(client: Record<string, unknown>): Promise<HTMLElement> {
    TestBed.configureTestingModule({
        imports: [AccessPanel],
        providers: [
            provideZonelessChangeDetection(),
            { provide: ComponentFixtureAutoDetect, useValue: true },
            DocumentAccessStore,
            { provide: ApiClient, useValue: client },
        ],
    });
    const fixture = TestBed.createComponent(AccessPanel);
    await TestBed.inject(DocumentAccessStore).open({ id: 'd-1', title: 'leave.pdf' });
    await fixture.whenStable();
    fixture.detectChanges();
    return fixture.nativeElement as HTMLElement;
}

function chip(root: HTMLElement, label: string): HTMLButtonElement {
    const found = [...root.querySelectorAll<HTMLButtonElement>('el-chip button')].find(
        (b) => b.textContent?.trim() === label,
    );
    if (!found) throw new Error(`no chip "${label}"`);
    return found;
}

function giveAccess(root: HTMLElement): HTMLButtonElement {
    const found = [...root.querySelectorAll<HTMLButtonElement>('el-button button')].find((b) =>
        b.textContent?.includes('Give access'),
    );
    if (!found) throw new Error('no Give access button');
    return found;
}

describe('AccessPanel', () => {
    it('shows who has access to the document', async () => {
        const root = await open(api());
        expect(root.textContent).toContain('Who can access leave.pdf');
        expect(root.querySelector('.access__entry')?.textContent).toContain('Priya');
        expect(root.querySelector('.access__entry')?.textContent).toContain('Can manage');
    });

    it('grants the chosen group the chosen permission', async () => {
        const client = api();
        const root = await open(client);

        chip(root, 'Group: hr').click();
        chip(root, 'Can edit').click();
        await vi.waitFor(() => expect(giveAccess(root).disabled).toBe(false));
        giveAccess(root).click();

        await vi.waitFor(() =>
            expect(client['grantDocumentAccess']).toHaveBeenCalledWith('d-1', {
                principalType: 'group',
                principalId: 'g-1',
                permission: 'write',
            }),
        );
    });

    it("shows the server's reason when a change is refused", async () => {
        const refused = new HttpErrorResponse({
            status: 409,
            error: { message: 'A document needs at least one admin grant' },
        });
        const root = await open(
            api({ revokeDocumentAccess: vi.fn(() => throwError(() => refused)) }),
        );

        root.querySelector<HTMLButtonElement>(
            '[aria-label="Remove access for Priya"] button, [aria-label="Remove access for Priya"]',
        )?.click();

        await vi.waitFor(() => {
            TestBed.tick();
            expect(root.textContent).toContain('A document needs at least one admin grant');
        });
    });
});
