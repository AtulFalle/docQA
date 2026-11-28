import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { type ReadinessResponse } from '@docqa/contracts';
import { DevSession } from '../auth/dev-session';
import { ApiClient } from './api-client';

describe('ApiClient', () => {
    let api: ApiClient;
    let http: HttpTestingController;

    beforeEach(() => {
        TestBed.configureTestingModule({
            providers: [provideHttpClient(), provideHttpClientTesting()],
        });
        api = TestBed.inject(ApiClient);
        http = TestBed.inject(HttpTestingController);
    });

    afterEach(() => http.verify());

    it('calls the versioned endpoints', () => {
        api.liveness().subscribe();
        api.info().subscribe();
        api.readiness().subscribe();
        http.expectOne('/api/v1/health').flush({ status: 'ok' });
        http.expectOne('/api/v1/info').flush({ service: 's', version: '1', environment: 'e' });
        http.expectOne('/api/v1/health/ready').flush({ status: 'ok', info: {}, error: {} });
    });

    it('maps a 503 readiness body to a value', () => {
        const body: ReadinessResponse = {
            status: 'error',
            info: { database: { status: 'up' } },
            error: { aiService: { status: 'down' } },
        };
        let result: ReadinessResponse | undefined;
        api.readiness().subscribe((r) => (result = r));
        http.expectOne('/api/v1/health/ready').flush(body, {
            status: 503,
            statusText: 'Service Unavailable',
        });
        expect(result).toEqual(body);
    });

    it('propagates other errors', () => {
        let failed = false;
        api.readiness().subscribe({ error: () => (failed = true) });
        http.expectOne('/api/v1/health/ready').flush('boom', {
            status: 500,
            statusText: 'Server Error',
        });
        expect(failed).toBe(true);
    });

    it('propagates a 503 without a readiness body', () => {
        let failed = false;
        api.readiness().subscribe({ error: () => (failed = true) });
        http.expectOne('/api/v1/health/ready').flush('down', {
            status: 503,
            statusText: 'Service Unavailable',
        });
        expect(failed).toBe(true);
    });

    it('lists dev users, or none when the backend is not in dev mode', () => {
        let users: unknown;
        api.devUsers().subscribe((u) => (users = u));
        http.expectOne('/api/v1/dev/users').flush(
            { statusCode: 404 },
            { status: 404, statusText: 'Not Found' },
        );
        expect(users).toEqual([]);
    });

    it('rates an answer with PUT', () => {
        api.rate('a-1', { rating: 'down' }).subscribe();
        const req = http.expectOne('/api/v1/answers/a-1/feedback');
        expect(req.request.method).toBe('PUT');
        expect(req.request.body).toEqual({ rating: 'down' });
        req.flush({ answerId: 'a-1', rating: 'down' });
    });

    it('asks with QUERY, an Idempotency-Key and the dev user', () => {
        TestBed.inject(DevSession).select('u_hr_1');
        const fetchMock = vi
            .spyOn(globalThis, 'fetch')
            .mockReturnValue(new Promise<Response>(() => undefined));
        const sub = api.ask('Leave?', 'key-12345678').subscribe();
        const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
        const headers = init.headers as Record<string, string>;
        expect(url).toBe('/api/v1/queries');
        expect(init.method).toBe('QUERY');
        expect(JSON.parse(String(init.body))).toEqual({ question: 'Leave?' });
        expect(headers['Idempotency-Key']).toBe('key-12345678');
        expect(headers['X-Docqa-Dev-User']).toBe('u_hr_1');
        expect(headers['X-Request-ID']).toMatch(/^[0-9a-f-]{36}$/);
        sub.unsubscribe();
        fetchMock.mockRestore();
        localStorage.clear();
    });
});
