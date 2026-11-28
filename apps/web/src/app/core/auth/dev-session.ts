import { Injectable, signal } from '@angular/core';

const STORAGE_KEY = 'docqa.devUser';

/**
 * Which seeded user the app acts as while the backend runs with AUTH_MODE=dev (local only).
 * Sent as X-Docqa-Dev-User on every API call; remembered in this browser when storage works.
 */
@Injectable({ providedIn: 'root' })
export class DevSession {
    private readonly selected = signal<string | null>(readStored());

    readonly user = this.selected.asReadonly();

    select(subject: string): void {
        this.selected.set(subject);
        try {
            localStorage.setItem(STORAGE_KEY, subject);
        } catch {
            // Storage can be unavailable (private mode); the choice then lasts for this tab only.
        }
    }
}

function readStored(): string | null {
    try {
        return localStorage.getItem(STORAGE_KEY);
    } catch {
        return null;
    }
}
