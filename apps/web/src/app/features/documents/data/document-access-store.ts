import { HttpErrorResponse } from '@angular/common/http';
import { inject, Injectable, signal } from '@angular/core';
import {
    type AccessPrincipals,
    type DocumentAccessEntry,
    type GrantDocumentAccessRequest,
} from '@docqa/contracts';
import { firstValueFrom, type Observable } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';

/** The document whose access is being managed. */
export interface AccessTarget {
    id: string;
    title: string;
}

export type AccessView =
    | { kind: 'closed' }
    | { kind: 'loading' }
    | { kind: 'loaded' }
    | { kind: 'error'; message: string };

const EMPTY_PRINCIPALS: AccessPrincipals = { users: [], groups: [] };

/** The backend's message (ApiErrorResponse), or a generic one. */
export function accessErrorMessage(err: unknown): string {
    if (err instanceof HttpErrorResponse) {
        const body: unknown = err.error;
        if (typeof body === 'object' && body !== null && 'message' in body) {
            const message = (body as { message: unknown }).message;
            if (typeof message === 'string' && message) return message;
        }
    }
    return 'Something went wrong. Please try again.';
}

/**
 * Who may access one document, for its managers. Changes go to the backend and the grants shown
 * are always the ones it returned, so a refused change never appears applied.
 */
@Injectable()
export class DocumentAccessStore {
    private readonly api = inject(ApiClient);

    readonly target = signal<AccessTarget | null>(null);
    readonly view = signal<AccessView>({ kind: 'closed' });
    readonly entries = signal<DocumentAccessEntry[]>([]);
    readonly principals = signal<AccessPrincipals>(EMPTY_PRINCIPALS);
    readonly actionError = signal<string | null>(null);
    readonly busy = signal(false);

    async open(target: AccessTarget): Promise<void> {
        this.target.set(target);
        this.actionError.set(null);
        this.view.set({ kind: 'loading' });
        try {
            const [access, principals] = await Promise.all([
                firstValueFrom(this.api.documentAccess(target.id)),
                firstValueFrom(this.api.accessPrincipals()),
            ]);
            if (this.target()?.id !== target.id) return; // another document was opened meanwhile
            this.entries.set(access.entries);
            this.principals.set(principals);
            this.view.set({ kind: 'loaded' });
        } catch (err) {
            this.view.set({ kind: 'error', message: accessErrorMessage(err) });
        }
    }

    close(): void {
        this.target.set(null);
        this.view.set({ kind: 'closed' });
    }

    grant(body: GrantDocumentAccessRequest): Promise<boolean> {
        const target = this.target();
        if (!target) return Promise.resolve(false);
        return this.send(this.api.grantDocumentAccess(target.id, body), target);
    }

    revoke(entry: DocumentAccessEntry): Promise<boolean> {
        const target = this.target();
        if (!target) return Promise.resolve(false);
        return this.send(this.api.revokeDocumentAccess(target.id, entry.id), target);
    }

    /** Sends one change, then shows the grants as the server now has them. */
    private async send(request: Observable<unknown>, target: AccessTarget): Promise<boolean> {
        this.busy.set(true);
        this.actionError.set(null);
        try {
            await firstValueFrom(request, { defaultValue: undefined });
            const access = await firstValueFrom(this.api.documentAccess(target.id));
            this.entries.set(access.entries);
            return true;
        } catch (err) {
            this.actionError.set(accessErrorMessage(err));
            return false;
        } finally {
            this.busy.set(false);
        }
    }
}
