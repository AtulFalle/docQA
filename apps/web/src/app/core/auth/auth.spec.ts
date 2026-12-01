import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { type ActivatedRouteSnapshot, type RouterStateSnapshot } from '@angular/router';
import { parseConfig } from '../config/app-config';
import { bearerInterceptor } from '../http/bearer.interceptor';
import { Auth, safeReturnUrl } from './auth';
import { signedInGuard } from './auth.guard';

describe('parseConfig', () => {
    it('reads dev mode and a complete oidc config', () => {
        expect(parseConfig({ authMode: 'dev' })).toEqual({ authMode: 'dev' });
        expect(
            parseConfig({ authMode: 'oidc', oidcIssuer: 'http://kc/realms/d', oidcClientId: 'w' }),
        ).toEqual({ authMode: 'oidc', oidcIssuer: 'http://kc/realms/d', oidcClientId: 'w' });
    });

    it.each([null, 'dev', {}, { authMode: 'oidc' }, { authMode: 'other', oidcIssuer: 'x' }])(
        'falls back to oidc without an issuer for %p (fail closed)',
        (raw) => {
            expect(parseConfig(raw)).toEqual({ authMode: 'oidc' });
        },
    );
});

describe('safeReturnUrl', () => {
    it.each([
        ['/documents?page=2', '/documents?page=2'],
        ['//evil.example/x', '/'],
        ['https://evil.example/', '/'],
        [undefined, '/'],
    ])('maps %p to %p', (value, expected) => {
        expect(safeReturnUrl(value)).toBe(expected);
    });
});

describe('with a signed-in user', () => {
    let auth: Auth;

    beforeEach(() => {
        TestBed.configureTestingModule({
            providers: [
                provideHttpClient(withInterceptors([bearerInterceptor])),
                provideHttpClientTesting(),
            ],
        });
        auth = TestBed.inject(Auth);
    });

    function signIn(token: string | null): void {
        auth.enabled.set(true);
        vi.spyOn(auth, 'accessToken').mockReturnValue(token);
        vi.spyOn(auth, 'signedIn').mockReturnValue(token !== null);
    }

    it('sends the access token to the backend only', () => {
        signIn('t0ken');
        const http = TestBed.inject(HttpClient);
        const backend = TestBed.inject(HttpTestingController);

        http.get('/api/v1/documents').subscribe();
        http.get('https://elsewhere.example/x').subscribe();

        expect(backend.expectOne('/api/v1/documents').request.headers.get('Authorization')).toBe(
            'Bearer t0ken',
        );
        expect(
            backend.expectOne('https://elsewhere.example/x').request.headers.has('Authorization'),
        ).toBe(false);
        backend.verify();
    });

    it('lets signed-in users through and sends others to sign in, keeping the page', () => {
        const route = {} as ActivatedRouteSnapshot;
        const state = { url: '/documents' } as RouterStateSnapshot;
        const signInSpy = vi.spyOn(auth, 'signIn').mockResolvedValue();

        signIn('t0ken');
        expect(TestBed.runInInjectionContext(() => signedInGuard(route, state))).toBe(true);

        signIn(null);
        expect(TestBed.runInInjectionContext(() => signedInGuard(route, state))).toBe(false);
        expect(signInSpy).toHaveBeenCalledWith('/documents');
    });

    it('leaves every page open in dev mode', () => {
        const state = { url: '/ask' } as RouterStateSnapshot;
        expect(
            TestBed.runInInjectionContext(() => signedInGuard({} as ActivatedRouteSnapshot, state)),
        ).toBe(true);
    });
});
