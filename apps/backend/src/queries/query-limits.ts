import { Inject, Injectable } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { type Env } from '../config/env';
import { REDIS_CLIENT } from '../redis/redis.module';
import { RedisClient } from '../redis/redis.client';

interface NewClaim {
    kind: 'new';
}
interface InProgressClaim {
    kind: 'in_progress';
}
interface ExistingClaim {
    kind: 'existing';
    queryId: string;
}

/** Result of claiming an Idempotency-Key. */
export type IdempotencyClaim = NewClaim | InProgressClaim | ExistingClaim;

const PENDING = 'pending';

const WINDOW_SECONDS = 60;

/**
 * Per-user limits kept in Redis, so every backend instance shares them:
 *
 * - a fixed one-minute window of questions per user (INCR + EXPIRE);
 * - Idempotency-Key claims: the first request with a key claims it (SET NX EX), then binds it
 *   to the query it stored. A retry gets that query back and replays its answer; a retry while
 *   the first request has not stored its query yet is told it is in progress.
 */
@Injectable()
export class QueryLimits {
    private readonly perMinute: number;
    private readonly idempotencyTtl: number;

    constructor(
        @Inject(REDIS_CLIENT) private readonly redis: RedisClient,
        config: ConfigService<Env, true>,
    ) {
        this.perMinute = config.get('QUERY_RATE_LIMIT_PER_MINUTE', { infer: true });
        this.idempotencyTtl = config.get('IDEMPOTENCY_TTL_SECONDS', { infer: true });
    }

    /** Counts one question; returns the seconds to wait when the user is over the limit. */
    async takeQuestion(userId: string, now = Date.now()): Promise<number | undefined> {
        const window = Math.floor(now / 1000 / WINDOW_SECONDS);
        const key = `docqa:rl:query:${userId}:${window}`;
        const count = Number(await this.redis.command('INCR', key));
        if (count === 1) await this.redis.command('EXPIRE', key, WINDOW_SECONDS * 2);
        if (count <= this.perMinute) return undefined;
        return WINDOW_SECONDS - (Math.floor(now / 1000) % WINDOW_SECONDS);
    }

    /** Claims `key`, or reports what an earlier request with the same key did. */
    async claim(tenantId: string, userId: string, key: string): Promise<IdempotencyClaim> {
        const redisKey = idempotencyKey(tenantId, userId, key);
        const set = await this.redis.command(
            'SET',
            redisKey,
            PENDING,
            'NX',
            'EX',
            this.idempotencyTtl,
        );
        if (set === 'OK') return { kind: 'new' };
        const existing = await this.redis.command('GET', redisKey);
        if (existing === PENDING) return { kind: 'in_progress' };
        if (typeof existing === 'string') return { kind: 'existing', queryId: existing };
        return this.claim(tenantId, userId, key);
    }

    /** Points a claimed key at the query it stored. */
    async bind(tenantId: string, userId: string, key: string, queryId: string): Promise<void> {
        const redisKey = idempotencyKey(tenantId, userId, key);
        await this.redis.command('SET', redisKey, queryId, 'XX', 'KEEPTTL');
    }

    /** Frees a key whose query could not be stored, so a retry starts over. */
    async release(tenantId: string, userId: string, key: string): Promise<void> {
        await this.redis.command('DEL', idempotencyKey(tenantId, userId, key));
    }
}

function idempotencyKey(tenantId: string, userId: string, key: string): string {
    return `docqa:idem:query:${tenantId}:${userId}:${key}`;
}
