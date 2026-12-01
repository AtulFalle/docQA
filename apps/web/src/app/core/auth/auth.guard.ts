import { inject } from '@angular/core';
import { type CanActivateFn } from '@angular/router';
import { Auth } from './auth';

/**
 * Pages that need a signed-in user. In oidc mode a signed-out visit goes to Keycloak and comes
 * back to the same page; in dev mode every page is open (the dev user picker identifies you).
 */
export const signedInGuard: CanActivateFn = (_route, state) => {
    const auth = inject(Auth);
    if (!auth.enabled() || auth.signedIn()) return true;
    void auth.signIn(state.url);
    return false;
};
