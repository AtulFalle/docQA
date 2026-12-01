import { Injectable, signal } from '@angular/core';

/** How the backend identifies users; matches the backend's AUTH_MODE. */
export type AuthMode = 'dev' | 'oidc';

/** Settings the web server supplies at runtime (`/config.json`), so one build fits every env. */
export interface AppConfig {
    authMode: AuthMode;
    /** Realm URL, e.g. http://localhost:8180/realms/docqa. Required when authMode is oidc. */
    oidcIssuer?: string;
    /** Public client id in that realm, e.g. docqa-web. Required when authMode is oidc. */
    oidcClientId?: string;
}

/** Fail closed: if the config cannot be read, the app asks for a sign-in it cannot complete. */
const FALLBACK: AppConfig = { authMode: 'oidc' };

/** Parses `/config.json`; anything malformed falls back to the fail-closed default. */
export function parseConfig(raw: unknown): AppConfig {
    if (typeof raw !== 'object' || raw === null) return FALLBACK;
    const value = raw as Record<string, unknown>;
    if (value['authMode'] === 'dev') return { authMode: 'dev' };
    const issuer = value['oidcIssuer'];
    const clientId = value['oidcClientId'];
    if (typeof issuer !== 'string' || typeof clientId !== 'string' || !issuer || !clientId) {
        return FALLBACK;
    }
    return { authMode: 'oidc', oidcIssuer: issuer, oidcClientId: clientId };
}

/** The runtime config, loaded once before the app starts. */
@Injectable({ providedIn: 'root' })
export class ConfigService {
    private readonly current = signal<AppConfig>(FALLBACK);

    readonly config = this.current.asReadonly();

    async load(fetchFn: typeof fetch = fetch): Promise<AppConfig> {
        try {
            const response = await fetchFn('/config.json', { cache: 'no-store' });
            this.current.set(response.ok ? parseConfig(await response.json()) : FALLBACK);
        } catch {
            this.current.set(FALLBACK);
        }
        return this.current();
    }
}
