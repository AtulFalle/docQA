import { type HttpInterceptorFn } from '@angular/common/http';
import { inject } from '@angular/core';
import { DevSession } from '../auth/dev-session';

export const DEV_USER_HEADER = 'X-Docqa-Dev-User';

/** Adds the chosen dev user to backend requests (AUTH_MODE=dev, local only). */
export const devUserInterceptor: HttpInterceptorFn = (req, next) => {
    const user = inject(DevSession).user();
    if (!user || !req.url.startsWith('/api/') || req.headers.has(DEV_USER_HEADER)) {
        return next(req);
    }
    return next(req.clone({ setHeaders: { [DEV_USER_HEADER]: user } }));
};
