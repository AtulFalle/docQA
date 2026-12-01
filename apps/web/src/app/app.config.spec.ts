import { ApplicationInitStatus } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { appConfig } from './app.config';
import { Auth } from './core/auth/auth';
import { ConfigService } from './core/config/app-config';

describe('appConfig initializers', () => {
    afterEach(() => vi.restoreAllMocks());

    it('load /config.json and set up auth before the app starts', async () => {
        vi.spyOn(globalThis, 'fetch').mockResolvedValue(
            new Response(JSON.stringify({ authMode: 'dev' }), { status: 200 }),
        );
        TestBed.configureTestingModule({ providers: appConfig.providers });

        await TestBed.inject(ApplicationInitStatus).donePromise;

        expect(TestBed.inject(ConfigService).config()).toEqual({ authMode: 'dev' });
        expect(TestBed.inject(Auth).enabled()).toBe(false);
    });
});
