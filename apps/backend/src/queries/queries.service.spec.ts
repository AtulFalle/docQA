import { ConflictException, HttpException } from '@nestjs/common';
import { type ConfigService } from '@nestjs/config';
import { type PinoLogger } from 'nestjs-pino';
import { type QueryAnswer } from '@docqa/contracts';
import { type Principal } from '../auth/principal';
import { type Env } from '../config/env';
import {
    type AiAnswer,
    type AiAnswerEvent,
    type AiAnswerStream,
    AiServiceError,
} from './ai-answer.stream';
import { type IdempotencyClaim, type QueryLimits } from './query-limits';
import { type QueryStore, type StoredQuery, toQueryAnswer } from './query.store';
import { QueriesService } from './queries.service';
import { type SseChannel } from './sse-channel';

const principal: Principal = { tenantId: 't-1', userId: 'u-1', role: 'member', groupIds: [] };
const aiAnswer: AiAnswer = {
    answer: 'Twenty days [1].',
    abstained: false,
    model: 'fake-llm',
    prompt_version: 'answer_v1',
    answer_id: 'a-1',
    citations: [
        {
            ordinal: 1,
            chunk_id: 'c-1',
            document_id: 'd-1',
            document_version_id: 'v-1',
            page_start: 2,
            quote: 'Employees get twenty days.',
            score: 0.8,
        },
    ],
};
const answer: QueryAnswer = toQueryAnswer('q-1', aiAnswer, new Map([['d-1', 'Leave policy']]));

class FakeChannel {
    events: [string, unknown][] = [];
    headers: Record<string, string> = {};
    opened = false;
    ended = false;
    closedByClient = false;
    private readonly listeners: (() => void)[] = [];
    setHeader(name: string, value: string): void {
        this.headers[name] = value;
    }
    onClientClose(listener: () => void): void {
        this.listeners.push(listener);
    }
    open(): void {
        this.opened = true;
    }
    send(event: string, payload: unknown): void {
        this.events.push([event, payload]);
    }
    end(): void {
        this.ended = true;
    }
    leave(): void {
        this.closedByClient = true;
        this.listeners.forEach((listener) => listener());
    }
    names(): string[] {
        return this.events.map(([name]) => name);
    }
}

interface Fakes {
    wait?: number;
    claims?: IdempotencyClaim[];
    stored?: StoredQuery;
    events?: AiAnswerEvent[];
    throws?: unknown;
}

function setup(fakes: Fakes = {}) {
    const claims = [...(fakes.claims ?? [])];
    const limits = {
        takeQuestion: jest.fn(async () => fakes.wait),
        claim: jest.fn(async () => claims.shift() ?? { kind: 'new' }),
        bind: jest.fn(async () => undefined),
        release: jest.fn(async () => undefined),
    };
    const store = {
        create: jest.fn(async () => 'q-1'),
        finish: jest.fn(async () => answer),
        fail: jest.fn(async () => undefined),
        load: jest.fn(async () => fakes.stored),
    };
    const ai = {
        answer: jest.fn(async function* () {
            for (const event of fakes.events ?? []) yield event;
            if (fakes.throws !== undefined) throw fakes.throws;
        }),
    };
    const logger = { setContext: jest.fn(), info: jest.fn(), error: jest.fn() };
    const config = { get: () => 5000 } as unknown as ConfigService<Env, true>;
    const service = new QueriesService(
        limits as unknown as QueryLimits,
        store as unknown as QueryStore,
        ai as unknown as AiAnswerStream,
        logger as unknown as PinoLogger,
        config,
    );
    const channel = new FakeChannel();
    const ask = (idempotencyKey?: string): Promise<void> =>
        service.ask(
            { question: 'Leave?', principal, requestId: 'req-1', idempotencyKey },
            channel as unknown as SseChannel,
        );
    return { limits, store, ai, logger, channel, ask };
}

describe('QueriesService', () => {
    it('stores the query, relays deltas and sends the answer with titles', async () => {
        const { store, channel, ask } = setup({
            events: [
                { kind: 'delta', text: 'Twenty ' },
                { kind: 'delta', text: 'days [1].' },
                { kind: 'done', answer: aiAnswer },
            ],
        });

        await ask();

        expect(channel.names()).toEqual(['query', 'delta', 'delta', 'done']);
        expect(channel.events[0][1]).toEqual({
            queryId: 'q-1',
            requestId: 'req-1',
            replayed: false,
        });
        expect(channel.events[3][1]).toEqual(answer);
        expect(store.create).toHaveBeenCalledWith(
            principal,
            'Leave?',
            expect.objectContaining({ requestId: 'req-1' }),
        );
        const timings = (store.finish.mock.calls[0] as unknown[])[3] as {
            timeToFirstTokenMs?: number;
        };
        expect(timings.timeToFirstTokenMs).toBeDefined();
        expect(channel.opened && channel.ended).toBe(true);
    });

    it('refuses with 429 and Retry-After before streaming when over the limit', async () => {
        const { store, channel, ask } = setup({ wait: 12 });
        await expect(ask()).rejects.toBeInstanceOf(HttpException);
        expect(channel.headers['Retry-After']).toBe('12');
        expect(channel.opened).toBe(false);
        expect(store.create).not.toHaveBeenCalled();
    });

    it('forwards an ai-api error event and marks the query failed', async () => {
        const error = { statusCode: 503, error: 'provider_unavailable', message: 'down' };
        const { store, channel, ask } = setup({ events: [{ kind: 'error', error }] });

        await ask();

        expect(channel.names()).toEqual(['query', 'error']);
        expect(channel.events[1][1]).toEqual({ ...error, requestId: 'req-1' });
        expect(store.fail).toHaveBeenCalledWith(principal, 'q-1', expect.any(Number));
    });

    it('turns a refused ai-api call into a 502 error event', async () => {
        const { channel, ask } = setup({ throws: new AiServiceError(401) });
        await ask();
        expect(channel.events[1]).toEqual([
            'error',
            expect.objectContaining({ statusCode: 502, error: 'ai_service_error' }),
        ]);
    });

    it('reports a timeout as 504', async () => {
        const { channel, ask } = setup({ throws: new DOMException('slow', 'TimeoutError') });
        await ask();
        expect(channel.events[1]).toEqual(['error', expect.objectContaining({ statusCode: 504 })]);
    });

    it('sends an error when the stream ends without an answer', async () => {
        const { channel, ask } = setup({ events: [{ kind: 'delta', text: 'half' }] });
        await ask();
        expect(channel.names()).toEqual(['query', 'delta', 'error']);
    });

    it('marks the query failed without an error event when the browser leaves', async () => {
        const { store, channel, ask, ai } = setup();
        ai.answer.mockImplementation(async function* () {
            channel.leave();
            if (channel.closedByClient) throw new DOMException('aborted', 'AbortError');
            yield { kind: 'delta', text: 'never sent' };
        });
        await ask();
        expect(channel.names()).toEqual(['query']);
        expect(store.fail).toHaveBeenCalled();
    });

    describe('Idempotency-Key', () => {
        it('binds a new key to the stored query', async () => {
            const { limits, ask } = setup({ events: [{ kind: 'done', answer: aiAnswer }] });
            await ask('key-12345');
            expect(limits.bind).toHaveBeenCalledWith('t-1', 'u-1', 'key-12345', 'q-1');
        });

        it('replays an answered query without asking ai-api again', async () => {
            const { ai, store, channel, ask } = setup({
                claims: [{ kind: 'existing', queryId: 'q-1' }],
                stored: { status: 'answered', answer },
            });
            await ask('key-12345');
            expect(channel.names()).toEqual(['query', 'done']);
            expect(channel.events[0][1]).toEqual(expect.objectContaining({ replayed: true }));
            expect(ai.answer).not.toHaveBeenCalled();
            expect(store.create).not.toHaveBeenCalled();
        });

        it('refuses with 409 while the first request is still running', async () => {
            const { ask } = setup({ claims: [{ kind: 'in_progress' }] });
            await expect(ask('key-12345')).rejects.toBeInstanceOf(ConflictException);
        });

        it('starts over when the earlier attempt failed', async () => {
            const { limits, store, ask } = setup({
                claims: [{ kind: 'existing', queryId: 'q-0' }, { kind: 'new' }],
                stored: { status: 'failed' },
                events: [{ kind: 'done', answer: aiAnswer }],
            });
            await ask('key-12345');
            expect(limits.release).toHaveBeenCalled();
            expect(store.create).toHaveBeenCalled();
        });

        it('frees the key when the query cannot be stored', async () => {
            const { limits, store, ask } = setup();
            store.create.mockRejectedValueOnce(new Error('db down'));
            await expect(ask('key-12345')).rejects.toThrow('db down');
            expect(limits.release).toHaveBeenCalledWith('t-1', 'u-1', 'key-12345');
        });
    });
});
