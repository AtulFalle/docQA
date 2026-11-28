import { Global, Inject, Injectable, Module, type OnModuleDestroy } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { type Env } from '../config/env';
import { RedisClient } from './redis.client';

export const REDIS_CLIENT = Symbol('REDIS_CLIENT');

/** Closes the shared connection on shutdown. */
@Injectable()
export class RedisShutdown implements OnModuleDestroy {
    constructor(@Inject(REDIS_CLIENT) private readonly redis: RedisClient) {}

    async onModuleDestroy(): Promise<void> {
        await this.redis.quit();
    }
}

/** One Redis connection for the app (rate limits, idempotency keys). It opens on first use. */
@Global()
@Module({
    providers: [
        {
            provide: REDIS_CLIENT,
            inject: [ConfigService],
            useFactory: (config: ConfigService<Env, true>): RedisClient =>
                new RedisClient({ url: config.get('REDIS_URL', { infer: true }) }),
        },
        RedisShutdown,
    ],
    exports: [REDIS_CLIENT],
})
export class RedisModule {}
