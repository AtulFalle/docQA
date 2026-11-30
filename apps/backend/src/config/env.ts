import { z } from 'zod';

const baseSchema = z.object({
    NODE_ENV: z.enum(['development', 'test', 'production']).default('development'),
    PORT: z.coerce.number().int().min(1).max(65535).default(3000),
    DATABASE_URL: z.url(),
    AI_SERVICE_URL: z.url().default('http://localhost:8001'),
    LOG_LEVEL: z
        .enum(['fatal', 'error', 'warn', 'info', 'debug', 'trace', 'silent'])
        .default('info'),
    SERVICE_NAME: z.string().min(1).default('docqa-backend'),
    /** Deployment environment, same values as DOCQA_ENV in the Python services. */
    APP_ENV: z.enum(['local', 'dev', 'staging', 'prod']).default('local'),
    APP_VERSION: z.string().min(1).default('0.1.0'),
    OTEL_ENABLED: z.stringbool().default(false),
    OTEL_EXPORTER_OTLP_ENDPOINT: z.url().optional(),
    /**
     * How users are identified. `dev` trusts the X-Docqa-Dev-User header naming a seeded user
     * and is refused unless APP_ENV=local. `oidc` (Keycloak, M8) is the default and, until it
     * exists, rejects every request: fail closed.
     */
    AUTH_MODE: z.enum(['dev', 'oidc']).default('oidc'),
    REDIS_URL: z.url().default('redis://localhost:6379/0'),
    /** Questions one user may ask per minute. */
    QUERY_RATE_LIMIT_PER_MINUTE: z.coerce.number().int().min(1).max(10_000).default(20),
    /** How long an answer may take before the stream ends with an error. */
    QUERY_TIMEOUT_MS: z.coerce.number().int().min(1000).max(600_000).default(120_000),
    /** How long an Idempotency-Key replays the same query. */
    IDEMPOTENCY_TTL_SECONDS: z.coerce.number().int().min(60).max(604_800).default(86_400),
    /** Object storage (RustFS, S3 API) the backend talks to directly. */
    S3_ENDPOINT_URL: z.url().default('http://localhost:9000'),
    /**
     * Browser-facing origin that presigned part URLs are signed for. The web server (or the
     * Angular dev proxy) forwards `/<bucket>/…` from that origin to storage with the Host
     * header unchanged, so the signature verifies and the page's CSP stays `connect-src 'self'`.
     */
    S3_PUBLIC_URL: z.url().default('http://localhost:4200'),
    S3_REGION: z.string().min(1).default('us-east-1'),
    S3_ACCESS_KEY: z.string().min(1).default('rustfsadmin'),
    S3_SECRET_KEY: z.string().min(1).default('rustfsadmin'),
    S3_BUCKET: z.string().min(3).default('docqa-raw'),
    /** Timeout for one storage call from the backend (not the browser's part uploads). */
    S3_TIMEOUT_MS: z.coerce.number().int().min(500).max(120_000).default(10_000),
    /** Langfuse, for feedback scores on answer traces. Off unless both keys are set. */
    LANGFUSE_HOST: z.url().default('http://localhost:3001'),
    LANGFUSE_PUBLIC_KEY: z.string().min(1).optional(),
    LANGFUSE_SECRET_KEY: z.string().min(1).optional(),
});

export const envSchema = baseSchema.superRefine((env, ctx) => {
    if (env.AUTH_MODE === 'dev' && env.APP_ENV !== 'local') {
        ctx.addIssue({
            code: 'custom',
            path: ['AUTH_MODE'],
            message: 'AUTH_MODE=dev is only allowed when APP_ENV=local',
        });
    }
    if (Boolean(env.LANGFUSE_PUBLIC_KEY) !== Boolean(env.LANGFUSE_SECRET_KEY)) {
        ctx.addIssue({
            code: 'custom',
            path: ['LANGFUSE_SECRET_KEY'],
            message: 'set both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY, or neither',
        });
    }
});

export type Env = z.infer<typeof baseSchema>;

/** Validates raw environment variables; throws a readable error listing every invalid key. */
export function validateEnv(raw: Record<string, unknown>): Env {
    const result = envSchema.safeParse(raw);
    if (result.success) {
        return result.data;
    }
    const lines = result.error.issues.map((issue) => {
        const key = issue.path.length > 0 ? issue.path.join('.') : '(root)';
        return `  - ${key}: ${issue.message}`;
    });
    throw new Error(`Invalid environment configuration:\n${lines.join('\n')}`);
}
