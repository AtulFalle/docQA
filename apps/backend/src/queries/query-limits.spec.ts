import { type ConfigService } from '@nestjs/config';
import { type Env } from '../config/env';
import { type RedisClient, type RedisReply } from '../redis/redis.client';
import { QueryLimits } from './query-limits';

/** In-memory stand-in for the handful of commands QueryLimits sends. */
class MemoryRedis {
    readonly store = new Map<string, string>();
    readonly commands: (string | number)[][] = [];

    async command(...args: (string | number)[]): Promise<RedisReply> {
        this.commands.push(args);
        const [name, key, value, ...flags] = args.map(String);
        const handler = this.handlers[name];
        return handler ? handler(key, value, flags) : 'OK';
    }

    private readonly handlers: Record<
        string,
        (key: string, value: string, flags: string[]) => RedisReply
    > = {
        INCR: (key) => {
            const next = Number(this.store.get(key) ?? 0) + 1;
            this.store.set(key, String(next));
            return next;
        },
        SET: (key, value, flags) => {
            if (flags.includes('NX') && this.store.has(key)) return null;
            if (flags.includes('XX') && !this.store.has(key)) return null;
            this.store.set(key, value);
            return 'OK';
        },
        GET: (key) => this.store.get(key) ?? null,
        DEL: (key) => (this.store.delete(key) ? 1 : 0),
    };
}

function limits(perMinute = 2): { redis: MemoryRedis; limits: QueryLimits } {
    const redis = new MemoryRedis();
    const values = { QUERY_RATE_LIMIT_PER_MINUTE: perMinute, IDEMPOTENCY_TTL_SECONDS: 600 };
    const config = {
        get: (key: keyof typeof values) => values[key],
    } as unknown as ConfigService<Env, true>;
    return { redis, limits: new QueryLimits(redis as unknown as RedisClient, config) };
}

describe('QueryLimits', () => {
    const now = Date.UTC(2026, 10, 28, 12, 0, 45);

    it('lets a user ask up to the limit per minute, then says how long to wait', async () => {
        const { redis, limits: l } = limits(2);
        expect(await l.takeQuestion('u1', now)).toBeUndefined();
        expect(await l.takeQuestion('u1', now)).toBeUndefined();
        expect(await l.takeQuestion('u1', now)).toBe(15);
        expect(await l.takeQuestion('u2', now)).toBeUndefined();
        expect(redis.commands.filter((c) => c[0] === 'EXPIRE')).toHaveLength(2);
    });

    it('starts a new window each minute', async () => {
        const { limits: l } = limits(1);
        expect(await l.takeQuestion('u1', now)).toBeUndefined();
        expect(await l.takeQuestion('u1', now + 60_000)).toBeUndefined();
    });

    it('claims a key, binds it to a query, and hands that query to a retry', async () => {
        const { limits: l } = limits();
        expect(await l.claim('t', 'u', 'key-12345')).toEqual({ kind: 'new' });
        expect(await l.claim('t', 'u', 'key-12345')).toEqual({ kind: 'in_progress' });
        await l.bind('t', 'u', 'key-12345', 'q-1');
        expect(await l.claim('t', 'u', 'key-12345')).toEqual({ kind: 'existing', queryId: 'q-1' });
        expect(await l.claim('t', 'other-user', 'key-12345')).toEqual({ kind: 'new' });
    });

    it('releases a key so the next request starts over', async () => {
        const { limits: l } = limits();
        await l.claim('t', 'u', 'key-12345');
        await l.release('t', 'u', 'key-12345');
        expect(await l.claim('t', 'u', 'key-12345')).toEqual({ kind: 'new' });
    });
});
