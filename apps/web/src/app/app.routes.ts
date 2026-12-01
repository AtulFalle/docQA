import { type Route } from '@angular/router';
import { signedInGuard } from './core/auth/auth.guard';

export const appRoutes: Route[] = [
    {
        path: '',
        pathMatch: 'full',
        title: 'System status',
        loadComponent: () => import('./features/status/status-page').then((m) => m.StatusPage),
    },
    {
        path: 'ask',
        title: 'Ask',
        canActivate: [signedInGuard],
        loadComponent: () => import('./features/ask/ask-page').then((m) => m.AskPage),
    },
    {
        path: 'documents',
        title: 'Documents',
        canActivate: [signedInGuard],
        loadComponent: () =>
            import('./features/documents/documents-page').then((m) => m.DocumentsPage),
    },
    {
        path: 'admin',
        title: 'Administration',
        loadComponent: () => import('./features/admin/admin-page').then((m) => m.AdminPage),
    },
    {
        path: '**',
        title: 'Page not found',
        loadComponent: () =>
            import('./features/not-found/not-found-page').then((m) => m.NotFoundPage),
    },
];
