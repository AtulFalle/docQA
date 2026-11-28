import { ConflictException, HttpException, HttpStatus, Injectable } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { trace } from '@opentelemetry/api';
import { PinoLogger } from 'nestjs-pino';
import { type ApiErrorResponse, type QueryStartedEvent } from '@docqa/contracts';
import { type Principal } from '../auth/principal';
import { type Env } from '../config/env';
import { AiAnswerStream, AiServiceError } from './ai-answer.stream';
import { QueryLimits } from './query-limits';
import { QueryStore } from './query.store';
import { QueryMetrics, type QueryOutcome } from './queries.metrics';
import { type SseChannel } from './sse-channel';

export interface AskInput {
    question: string;
    principal: Principal;
    requestId: string;
    idempotencyKey?: string;
}

/** What went wrong mid-stream, as the `error` event's envelope. */
function streamError(
    statusCode: number,
    error: string,
    message: string,
    requestId: string,
): ApiErrorResponse {
    return { statusCode, error, message, requestId };
}

/**
 * Answers one question as a server-sent event stream:
 *
 * 1. Refuse before streaming: over the per-user rate limit (429), or an Idempotency-Key whose
 *    first request is still running (409). A key whose query was answered replays that answer.
 * 2. Store the `queries` row and send `query`.
 * 3. Relay ai-api's `delta` events, then `done` with document titles on the citations, or
 *    `error`. The row gets the outcome and timings; the browser leaving aborts ai-api.
 */
@Injectable()
export class QueriesService {
    private readonly timeoutMs: number;
    private readonly metrics = new QueryMetrics();

    constructor(
        private readonly limits: QueryLimits,
        private readonly store: QueryStore,
        private readonly ai: AiAnswerStream,
        private readonly logger: PinoLogger,
        config: ConfigService<Env, true>,
    ) {
        this.timeoutMs = config.get('QUERY_TIMEOUT_MS', { infer: true });
        this.logger.setContext(QueriesService.name);
    }

    async ask(input: AskInput, channel: SseChannel): Promise<void> {
        const started = performance.now();
        await this.checkRateLimit(input.principal, channel);
        const key = input.idempotencyKey;
        if (key !== undefined && (await this.replayed(input, key, channel, started))) return;
        let queryId: string;
        try {
            queryId = await this.store.create(input.principal, input.question, {
                requestId: input.requestId,
                traceId: trace.getActiveSpan()?.spanContext().traceId,
            });
        } catch (err) {
            if (key !== undefined)
                await this.limits.release(input.principal.tenantId, input.principal.userId, key);
            throw err;
        }
        if (key !== undefined)
            await this.limits.bind(input.principal.tenantId, input.principal.userId, key, queryId);
        channel.open();
        channel.send('query', {
            queryId,
            requestId: input.requestId,
            replayed: false,
        } satisfies QueryStartedEvent);
        const outcome = await this.relay(input, queryId, channel, started);
        this.metrics.finished(outcome, (performance.now() - started) / 1000);
        this.logger.info(
            { queryId, outcome, durationMs: Math.round(performance.now() - started) },
            'query.answer.finished',
        );
        channel.end();
    }

    private async checkRateLimit(principal: Principal, channel: SseChannel): Promise<void> {
        const wait = await this.limits.takeQuestion(principal.userId);
        if (wait === undefined) return;
        this.metrics.refused('rate_limited');
        channel.setHeader('Retry-After', String(wait));
        throw new HttpException(
            {
                statusCode: HttpStatus.TOO_MANY_REQUESTS,
                error: 'rate_limited',
                message: `Too many questions. Try again in ${wait} s.`,
            },
            HttpStatus.TOO_MANY_REQUESTS,
        );
    }

    /** Handles an Idempotency-Key retry. Returns true when this request was answered by a replay. */
    private async replayed(
        input: AskInput,
        key: string,
        channel: SseChannel,
        started: number,
    ): Promise<boolean> {
        const { tenantId, userId } = input.principal;
        const claim = await this.limits.claim(tenantId, userId, key);
        if (claim.kind === 'new') return false;
        if (claim.kind === 'in_progress') this.inProgress();
        const stored =
            claim.kind === 'existing'
                ? await this.store.load(input.principal, claim.queryId)
                : undefined;
        if (stored?.status === 'pending') this.inProgress();
        if (claim.kind !== 'existing' || stored === undefined || stored.status === 'failed') {
            // Nothing worth replaying: start over under the same key.
            await this.limits.release(tenantId, userId, key);
            if ((await this.limits.claim(tenantId, userId, key)).kind !== 'new') this.inProgress();
            return false;
        }
        if (stored.status === 'pending') return false;
        channel.open();
        channel.send('query', {
            queryId: claim.queryId,
            requestId: input.requestId,
            replayed: true,
        } satisfies QueryStartedEvent);
        channel.send('done', stored.answer);
        channel.end();
        this.metrics.finished('replayed', (performance.now() - started) / 1000);
        return true;
    }

    private inProgress(): never {
        this.metrics.refused('in_progress');
        throw new ConflictException('A request with this Idempotency-Key is still being answered');
    }

    private async relay(
        input: AskInput,
        queryId: string,
        channel: SseChannel,
        started: number,
    ): Promise<QueryOutcome> {
        const abort = new AbortController();
        channel.onClientClose(() => abort.abort());
        const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(this.timeoutMs)]);
        let firstText: number | undefined;
        try {
            for await (const event of this.ai.answer(
                input.question,
                input.principal,
                queryId,
                signal,
            )) {
                if (event.kind === 'delta') {
                    firstText ??= this.firstText(started);
                    channel.send('delta', { text: event.text });
                } else if (event.kind === 'done') {
                    const timings = {
                        latencyMs: performance.now() - started,
                        timeToFirstTokenMs: firstText,
                    };
                    const answer = await this.store.finish(
                        input.principal,
                        queryId,
                        event.answer,
                        timings,
                    );
                    channel.send('done', answer);
                    return answer.abstained ? 'no_answer' : 'answered';
                } else {
                    channel.send('error', { ...event.error, requestId: input.requestId });
                    return this.failed(input.principal, queryId, started, 'failed');
                }
            }
            channel.send(
                'error',
                streamError(
                    502,
                    'ai_service_error',
                    'The answer stream ended early.',
                    input.requestId,
                ),
            );
            return this.failed(input.principal, queryId, started, 'failed');
        } catch (err) {
            return this.handleFailure(err, input, queryId, channel, started);
        }
    }

    private firstText(started: number): number {
        const ms = performance.now() - started;
        this.metrics.firstText(ms / 1000);
        return ms;
    }

    private async handleFailure(
        err: unknown,
        input: AskInput,
        queryId: string,
        channel: SseChannel,
        started: number,
    ): Promise<QueryOutcome> {
        if (channel.closedByClient)
            return this.failed(input.principal, queryId, started, 'cancelled');
        const timedOut = err instanceof DOMException && err.name === 'TimeoutError';
        if (!timedOut && !(err instanceof AiServiceError)) {
            this.logger.error({ err, queryId }, 'query.answer.failed');
        }
        channel.send(
            'error',
            timedOut
                ? streamError(504, 'timeout', 'The answer took too long.', input.requestId)
                : streamError(
                      502,
                      'ai_service_error',
                      'The AI service could not answer.',
                      input.requestId,
                  ),
        );
        return this.failed(input.principal, queryId, started, 'failed');
    }

    private async failed(
        principal: Principal,
        queryId: string,
        started: number,
        outcome: 'failed' | 'cancelled',
    ): Promise<QueryOutcome> {
        try {
            await this.store.fail(principal, queryId, performance.now() - started);
        } catch (err) {
            this.logger.error({ err, queryId }, 'query.status.update_failed');
        }
        return outcome;
    }
}
