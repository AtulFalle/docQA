import { Injectable, type OnModuleDestroy } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { PrismaPg } from '@prisma/adapter-pg';
import { type Prisma, PrismaClient } from '../generated/prisma/client';
import { type Env } from '../config/env';

/** Optional per-request identity carried into the database session. */
export interface TenantContext {
    userId?: string;
    requestId?: string;
}

@Injectable()
export class PrismaService extends PrismaClient implements OnModuleDestroy {
    /** `SET LOCAL ROLE …`; the role name is validated by the env schema (an identifier). */
    private readonly setRole: string;

    constructor(config: ConfigService<Env, true>) {
        super({
            adapter: new PrismaPg({
                connectionString: config.get('DATABASE_URL', { infer: true }),
            }),
        });
        this.setRole = `SET LOCAL ROLE "${config.get('DATABASE_RLS_ROLE', { infer: true })}"`;
    }

    async onModuleDestroy(): Promise<void> {
        await this.$disconnect();
    }

    /**
     * Runs `fn` in a transaction with the RLS context set: the application role (so policies
     * apply whatever role the connection logged in as), `app.tenant_id` (read by every tenant
     * policy), plus `app.user_id` and `app.request_id` for defaults and audit.
     * The settings last for this transaction only, so they are safe behind PgBouncer.
     */
    withTenant<T>(
        tenantId: string,
        fn: (tx: Prisma.TransactionClient) => Promise<T>,
        context: TenantContext = {},
    ): Promise<T> {
        return this.$transaction(async (tx) => {
            await tx.$executeRawUnsafe(this.setRole);
            await tx.$executeRaw`SELECT set_config('app.tenant_id', ${tenantId}, true),
                set_config('app.user_id', ${context.userId ?? ''}, true),
                set_config('app.request_id', ${context.requestId ?? ''}, true)`;
            return fn(tx);
        });
    }
}
