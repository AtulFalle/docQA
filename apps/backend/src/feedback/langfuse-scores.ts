import { Injectable } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { PinoLogger } from 'nestjs-pino';
import { type Env } from '../config/env';

const TIMEOUT_MS = 3000;
export const FEEDBACK_SCORE = 'user_feedback';

/**
 * Records user feedback as a score on the answer's Langfuse trace, whose id is the query id
 * (ai-api names traces that way). Best effort: Langfuse being down never fails the request.
 * Comments stay in Postgres; only the 1/0 value goes to Langfuse.
 */
@Injectable()
export class LangfuseScores {
    private readonly host: string;
    private readonly auth: string | undefined;

    constructor(
        config: ConfigService<Env, true>,
        private readonly logger: PinoLogger,
    ) {
        this.logger.setContext(LangfuseScores.name);
        this.host = config.get('LANGFUSE_HOST', { infer: true });
        const publicKey = config.get('LANGFUSE_PUBLIC_KEY', { infer: true });
        const secretKey = config.get('LANGFUSE_SECRET_KEY', { infer: true });
        this.auth =
            publicKey && secretKey
                ? Buffer.from(`${publicKey}:${secretKey}`).toString('base64')
                : undefined;
    }

    get enabled(): boolean {
        return this.auth !== undefined;
    }

    /** Sends the score; returns whether Langfuse accepted it. */
    async score(traceId: string, helpful: boolean): Promise<boolean> {
        if (this.auth === undefined) return false;
        try {
            const response = await fetch(`${this.host}/api/public/scores`, {
                method: 'POST',
                headers: {
                    Authorization: `Basic ${this.auth}`,
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({
                    // One score per trace and name: a changed rating replaces the earlier one.
                    id: `${traceId}-${FEEDBACK_SCORE}`,
                    traceId,
                    name: FEEDBACK_SCORE,
                    value: helpful ? 1 : 0,
                }),
                signal: AbortSignal.timeout(TIMEOUT_MS),
            });
            if (!response.ok) {
                this.logger.warn({ status: response.status, traceId }, 'langfuse.score.rejected');
            }
            return response.ok;
        } catch (err) {
            this.logger.warn({ err, traceId }, 'langfuse.score.failed');
            return false;
        }
    }
}
