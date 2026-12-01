import { HttpErrorResponse } from '@angular/common/http';
import { computed, inject, Injectable, signal } from '@angular/core';
import { type TenantGroup, type TenantUser } from '@docqa/contracts';
import { firstValueFrom, type Observable } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';

export type AdminView =
    | { kind: 'loading' }
    | { kind: 'loaded' }
    | { kind: 'forbidden' }
    | { kind: 'error'; message: string };

const HTTP_FORBIDDEN = 403;

/** The message the backend sent (ApiErrorResponse), or a generic one. */
export function errorMessage(err: unknown): string {
    if (err instanceof HttpErrorResponse) {
        const body: unknown = err.error;
        if (typeof body === 'object' && body !== null && 'message' in body) {
            const message = (body as { message: unknown }).message;
            if (typeof message === 'string' && message) return message;
        }
        if (err.status === 0) return 'The server could not be reached.';
    }
    return 'Something went wrong. Please try again.';
}

/**
 * Users and groups of the admin's tenant. Every change goes to the backend first and the lists
 * are reloaded from it, so the page never shows a change the server refused.
 */
@Injectable()
export class AdminStore {
    private readonly api = inject(ApiClient);

    readonly view = signal<AdminView>({ kind: 'loading' });
    readonly users = signal<TenantUser[]>([]);
    readonly groups = signal<TenantGroup[]>([]);
    /** The last refused change, shown above the lists until the next one. */
    readonly actionError = signal<string | null>(null);
    readonly busy = signal(false);

    readonly groupNames = computed((): ReadonlyMap<string, string> => {
        return new Map(this.groups().map((g) => [g.id, g.name]));
    });

    async load(): Promise<void> {
        try {
            const [users, groups] = await Promise.all([
                firstValueFrom(this.api.adminUsers()),
                firstValueFrom(this.api.adminGroups()),
            ]);
            this.users.set(users.items);
            this.groups.set(groups.items);
            this.view.set({ kind: 'loaded' });
        } catch (err) {
            this.view.set(
                err instanceof HttpErrorResponse && err.status === HTTP_FORBIDDEN
                    ? { kind: 'forbidden' }
                    : { kind: 'error', message: errorMessage(err) },
            );
        }
    }

    setRole(user: TenantUser, role: TenantUser['role']): Promise<boolean> {
        return this.change(this.api.updateAdminUser(user.id, { role }));
    }

    setDeactivated(user: TenantUser, deactivated: boolean): Promise<boolean> {
        return this.change(this.api.updateAdminUser(user.id, { deactivated }));
    }

    createGroup(name: string): Promise<boolean> {
        return this.change(this.api.createGroup({ name }));
    }

    deleteGroup(group: TenantGroup): Promise<boolean> {
        return this.change(this.api.deleteGroup(group.id));
    }

    setMember(group: TenantGroup, user: TenantUser, member: boolean): Promise<boolean> {
        return this.change(this.api.setGroupMember(group.id, user.id, member));
    }

    /** Sends one change, then reloads. Returns whether the server accepted it. */
    private async change(request: Observable<unknown>): Promise<boolean> {
        this.busy.set(true);
        this.actionError.set(null);
        try {
            await firstValueFrom(request, { defaultValue: undefined });
            return true;
        } catch (err) {
            this.actionError.set(errorMessage(err));
            return false;
        } finally {
            await this.load();
            this.busy.set(false);
        }
    }
}
