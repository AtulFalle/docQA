import { validateEnv } from './env';

describe('validateEnv', () => {
    it('applies defaults for optional values', () => {
        const env = validateEnv({ DATABASE_URL: 'postgresql://u:p@localhost:5432/db' });
        expect(env).toMatchObject({
            NODE_ENV: 'development',
            PORT: 3000,
            AI_SERVICE_URL: 'http://localhost:8001',
            LOG_LEVEL: 'info',
            SERVICE_NAME: 'docqa-backend',
            APP_VERSION: '0.1.0',
            OTEL_ENABLED: false,
        });
    });

    it('coerces PORT and parses OTEL_ENABLED', () => {
        const env = validateEnv({
            DATABASE_URL: 'postgresql://u:p@localhost:5432/db',
            PORT: '8080',
            OTEL_ENABLED: 'true',
        });
        expect(env.PORT).toBe(8080);
        expect(env.OTEL_ENABLED).toBe(true);
    });

    it('throws listing the invalid DATABASE_URL key', () => {
        expect(() => validateEnv({ DATABASE_URL: 'not a url' })).toThrow(/DATABASE_URL/);
    });

    it('runs tenant transactions as docqa_backend and accepts only a plain role name', () => {
        const url = 'postgresql://u:p@localhost:5432/db';
        expect(validateEnv({ DATABASE_URL: url }).DATABASE_RLS_ROLE).toBe('docqa_backend');
        expect(() =>
            validateEnv({ DATABASE_URL: url, DATABASE_RLS_ROLE: 'x"; DROP TABLE users; --' }),
        ).toThrow(/DATABASE_RLS_ROLE/);
    });

    it('throws when DATABASE_URL is missing', () => {
        expect(() => validateEnv({})).toThrow(/DATABASE_URL/);
    });

    it('defaults to fail-closed auth and the local Redis', () => {
        const env = validateEnv({ DATABASE_URL: 'postgresql://u:p@localhost:5432/db' });
        expect(env.AUTH_MODE).toBe('oidc');
        expect(env.REDIS_URL).toBe('redis://localhost:6379/0');
        expect(env.QUERY_RATE_LIMIT_PER_MINUTE).toBe(20);
    });

    it('allows dev auth locally and refuses it elsewhere', () => {
        const base = { DATABASE_URL: 'postgresql://u:p@localhost:5432/db', AUTH_MODE: 'dev' };
        expect(validateEnv({ ...base, APP_ENV: 'local' }).AUTH_MODE).toBe('dev');
        expect(() => validateEnv({ ...base, APP_ENV: 'prod' })).toThrow(/AUTH_MODE=dev/);
    });

    it('needs both Langfuse keys or neither', () => {
        expect(() =>
            validateEnv({
                DATABASE_URL: 'postgresql://u:p@localhost:5432/db',
                LANGFUSE_PUBLIC_KEY: 'pk',
            }),
        ).toThrow(/LANGFUSE_SECRET_KEY/);
    });
});
