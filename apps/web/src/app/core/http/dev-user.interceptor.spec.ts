import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { DevSession } from '../auth/dev-session';
import { devUserInterceptor } from './dev-user.interceptor';

describe('devUserInterceptor', () => {
    let client: HttpClient;
    let http: HttpTestingController;
    let session: DevSession;

    beforeEach(() => {
        localStorage.clear();
        TestBed.configureTestingModule({
            providers: [
                provideHttpClient(withInterceptors([devUserInterceptor])),
                provideHttpClientTesting(),
            ],
        });
        client = TestBed.inject(HttpClient);
        http = TestBed.inject(HttpTestingController);
        session = TestBed.inject(DevSession);
    });

    afterEach(() => http.verify());

    it('sends nothing until a user is chosen', () => {
        client.get('/api/v1/info').subscribe();
        expect(http.expectOne('/api/v1/info').request.headers.has('X-Docqa-Dev-User')).toBe(false);
    });

    it('sends the chosen user to the backend only, and remembers it', () => {
        session.select('u_hr_1');
        client.get('/api/v1/info').subscribe();
        client.get('/assets/x.json').subscribe();
        expect(http.expectOne('/api/v1/info').request.headers.get('X-Docqa-Dev-User')).toBe(
            'u_hr_1',
        );
        expect(http.expectOne('/assets/x.json').request.headers.has('X-Docqa-Dev-User')).toBe(
            false,
        );
        expect(localStorage.getItem('docqa.devUser')).toBe('u_hr_1');
    });
});
