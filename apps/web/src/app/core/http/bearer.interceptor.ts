import { type HttpInterceptorFn } from '@angular/common/http';
import { inject } from '@angular/core';
import { Auth } from '../auth/auth';

/** Adds the Keycloak access token to backend requests (AUTH_MODE=oidc). Never to other hosts. */
export const bearerInterceptor: HttpInterceptorFn = (req, next) => {
    const token = inject(Auth).accessToken();
    if (!token || !req.url.startsWith('/api/') || req.headers.has('Authorization')) {
        return next(req);
    }
    return next(req.clone({ setHeaders: { Authorization: `Bearer ${token}` } }));
};
