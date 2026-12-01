import { computed, Injectable, signal } from '@angular/core';
import { type User, UserManager, WebStorageStateStore } from 'oidc-client-ts';
import { type AppConfig } from '../config/app-config';

export const CALLBACK_PATH = '/auth/callback';

/** Who is signed in, as the header shows it. */
export interface SignedInUser {
    name: string;
    isAdmin: boolean;
}

interface ReturnState {
    returnUrl: string;
}

/** Same-origin paths only, so the callback can never redirect elsewhere. */
export function safeReturnUrl(value: unknown): string {
    return typeof value === 'string' && value.startsWith('/') && !value.startsWith('//')
        ? value
        : '/';
}

/**
 * Keycloak sign-in (authorization code + PKCE) through oidc-client-ts.
 *
 * Tokens live in session storage, so they end with the tab; the refresh token renews the access
 * token before it expires. In dev mode (AUTH_MODE=dev) this service stays inactive and the dev
 * user picker identifies the caller instead.
 */
@Injectable({ providedIn: 'root' })
export class Auth {
    private manager: UserManager | null = null;
    private readonly user = signal<User | null>(null);

    /** True when the backend expects Keycloak tokens. */
    readonly enabled = signal(false);
    readonly signedIn = computed((): boolean => {
        const user = this.user();
        return user !== null && !user.expired;
    });
    readonly profile = computed((): SignedInUser | null => {
        const user = this.user();
        if (!user) return null;
        const p = user.profile;
        const roles = (p['realm_access'] as { roles?: unknown } | undefined)?.roles;
        return {
            name: p.name ?? p.preferred_username ?? p.email ?? 'Signed in',
            isAdmin: Array.isArray(roles) && roles.includes('tenant-admin'),
        };
    });

    /** Sets up sign-in for `config`; finishes a sign-in redirect if this page load is one. */
    async init(config: AppConfig, location: Location = window.location): Promise<void> {
        if (config.authMode !== 'oidc' || !config.oidcIssuer || !config.oidcClientId) return;
        this.enabled.set(true);
        const manager = (this.manager = new UserManager({
            authority: config.oidcIssuer,
            client_id: config.oidcClientId,
            redirect_uri: `${location.origin}${CALLBACK_PATH}`,
            post_logout_redirect_uri: `${location.origin}/`,
            response_type: 'code',
            scope: 'openid profile email',
            automaticSilentRenew: true,
            userStore: new WebStorageStateStore({ store: sessionStorage }),
        }));
        manager.events.addUserLoaded((u) => this.user.set(u));
        manager.events.addUserUnloaded(() => this.user.set(null));
        manager.events.addSilentRenewError(() => this.user.set(null));
        if (location.pathname === CALLBACK_PATH) {
            await this.finishSignIn(manager);
            return;
        }
        this.user.set(await manager.getUser());
    }

    /** The current access token, or null when signed out or in dev mode. */
    accessToken(): string | null {
        const user = this.user();
        return user && !user.expired ? user.access_token : null;
    }

    /** Sends the browser to Keycloak; it comes back to `returnUrl` once signed in. */
    async signIn(returnUrl: string): Promise<void> {
        const state: ReturnState = { returnUrl: safeReturnUrl(returnUrl) };
        await this.manager?.signinRedirect({ state });
    }

    /** Ends the Keycloak session too, then returns to the start page. */
    async signOut(): Promise<void> {
        await this.manager?.signoutRedirect();
    }

    private async finishSignIn(manager: UserManager): Promise<void> {
        let returnUrl = '/';
        try {
            const user = await manager.signinRedirectCallback();
            this.user.set(user);
            returnUrl = safeReturnUrl((user.state as ReturnState | undefined)?.returnUrl);
        } catch {
            this.user.set(null);
        }
        // Drop ?code=…&state=… from the address bar before the router reads it.
        history.replaceState(history.state, '', returnUrl);
    }
}
