import { HttpErrorResponse } from '@angular/common/http';
import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { type TenantGroup, type TenantUser } from '@docqa/contracts';
import { of, throwError } from 'rxjs';
import { ApiClient } from '../../core/api/api-client';
import { AdminPage } from './admin-page';

const hr: TenantGroup = {
    id: 'g-hr',
    name: 'hr',
    source: 'local',
    memberCount: 1,
    createdAt: '2026-12-01T00:00:00Z',
};
const priya: TenantUser = {
    id: 'u-1',
    displayName: 'Priya',
    email: 'priya@example.test',
    role: 'member',
    deactivated: false,
    groupIds: ['g-hr'],
};
const arjun: TenantUser = { ...priya, id: 'u-2', displayName: 'Arjun', groupIds: [] };

function api(overrides: Record<string, unknown> = {}): Record<string, ReturnType<typeof vi.fn>> {
    return {
        adminUsers: vi.fn(() => of({ items: [priya, arjun] })),
        adminGroups: vi.fn(() => of({ items: [hr] })),
        updateAdminUser: vi.fn(() => of(priya)),
        createGroup: vi.fn(() => of(hr)),
        deleteGroup: vi.fn(() => of(undefined)),
        setGroupMember: vi.fn(() => of(undefined)),
        ...overrides,
    };
}

async function render(client: Record<string, unknown>): Promise<HTMLElement> {
    TestBed.configureTestingModule({
        imports: [AdminPage],
        providers: [provideZonelessChangeDetection(), { provide: ApiClient, useValue: client }],
    });
    const fixture = TestBed.createComponent(AdminPage);
    await fixture.whenStable();
    fixture.detectChanges();
    return fixture.nativeElement as HTMLElement;
}

function button(root: HTMLElement, label: string): HTMLElement {
    const found = root.querySelector<HTMLElement>(
        `[aria-label="${label}"] button, [aria-label="${label}"]`,
    );
    if (!found) throw new Error(`no button "${label}"`);
    return found;
}

describe('AdminPage', () => {
    it('lists users with their roles and group names', async () => {
        const root = await render(api());
        const text = root.textContent ?? '';
        expect(text).toContain('Priya');
        expect(text).toContain('Arjun');
        expect(text).toContain('Member');
        expect(root.querySelector('el-table[ariaLabel="Groups"]')?.textContent).toContain('hr');
    });

    it("shows a group's members as toggles", async () => {
        const root = await render(api());
        button(root, 'Choose members of hr').click();
        await vi.waitFor(() => {
            TestBed.tick();
            const card = root.querySelector('el-card');
            expect(card?.textContent).toContain('Members of hr');
            expect(card?.querySelectorAll('el-slide-toggle')).toHaveLength(2);
        });
    });

    it('tells members they are not admins instead of failing', async () => {
        const forbidden = new HttpErrorResponse({ status: 403 });
        const root = await render(api({ adminUsers: vi.fn(() => throwError(() => forbidden)) }));
        expect(root.textContent).toContain('Only tenant admins can manage users and groups.');
    });

    it('promotes a user, then reloads from the server', async () => {
        const client = api();
        const root = await render(client);

        button(root, 'Make admin: Priya').click();

        await vi.waitFor(() =>
            expect(client['updateAdminUser']).toHaveBeenCalledWith('u-1', { role: 'admin' }),
        );
        await vi.waitFor(() => expect(client['adminUsers']).toHaveBeenCalledTimes(2));
    });

    it('shows the server message when a change is refused', async () => {
        const refused = new HttpErrorResponse({
            status: 400,
            error: { message: 'You cannot demote or deactivate yourself' },
        });
        const client = api({ updateAdminUser: vi.fn(() => throwError(() => refused)) });
        const root = await render(client);

        button(root, 'Deactivate: Priya').click();

        await vi.waitFor(() => {
            TestBed.tick();
            expect(root.textContent).toContain('You cannot demote or deactivate yourself');
        });
    });
});
