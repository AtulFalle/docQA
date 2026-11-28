import { NotFoundException } from '@nestjs/common';
import { type ConfigService } from '@nestjs/config';
import { type PinoLogger } from 'nestjs-pino';
import { type Principal } from '../auth/principal';
import { type Env } from '../config/env';
import { type PrismaService } from '../prisma/prisma.service';
import { FeedbackService } from './feedback.service';
import { FEEDBACK_SCORE, LangfuseScores } from './langfuse-scores';

const principal: Principal = { tenantId: 't-1', userId: 'u-1', role: 'member', groupIds: [] };
const logger = { setContext: jest.fn(), warn: jest.fn() } as unknown as PinoLogger;

function scores(keys: boolean): LangfuseScores {
    const values: Record<string, string | undefined> = {
        LANGFUSE_HOST: 'http://langfuse.test',
        LANGFUSE_PUBLIC_KEY: keys ? 'pk' : undefined,
        LANGFUSE_SECRET_KEY: keys ? 'sk' : undefined,
    };
    const config = { get: (key: string) => values[key] } as unknown as ConfigService<Env, true>;
    return new LangfuseScores(config, logger);
}

describe('FeedbackService', () => {
    function setup(answer: { queryId: string } | null) {
        const tx = {
            answer: { findFirst: jest.fn(async () => answer) },
            feedback: { upsert: jest.fn(async () => ({})) },
        };
        const prisma = {
            withTenant: jest.fn(async (_t: string, fn: (t: unknown) => Promise<unknown>) => fn(tx)),
        } as unknown as PrismaService;
        const langfuse = { score: jest.fn(async () => true) } as unknown as LangfuseScores;
        return { tx, langfuse, service: new FeedbackService(prisma, langfuse) };
    }

    it('stores the rating for the user and scores the query trace', async () => {
        const { tx, langfuse, service } = setup({ queryId: 'q-1' });

        const result = await service.submit(principal, 'a-1', { rating: 'up', comment: 'clear' });

        expect(result).toEqual({ answerId: 'a-1', rating: 'up', comment: 'clear' });
        expect(tx.answer.findFirst).toHaveBeenCalledWith(
            expect.objectContaining({ where: { id: 'a-1', query: { userId: 'u-1' } } }),
        );
        expect(tx.feedback.upsert).toHaveBeenCalledWith({
            where: {
                tenantId_answerId_userId: { tenantId: 't-1', answerId: 'a-1', userId: 'u-1' },
            },
            create: {
                tenantId: 't-1',
                answerId: 'a-1',
                userId: 'u-1',
                rating: 'up',
                comment: 'clear',
            },
            update: { rating: 'up', comment: 'clear' },
        });
        expect(langfuse.score).toHaveBeenCalledWith('q-1', true);
    });

    it("refuses an answer that is not the user's", async () => {
        const { tx, service } = setup(null);
        await expect(service.submit(principal, 'a-1', { rating: 'down' })).rejects.toBeInstanceOf(
            NotFoundException,
        );
        expect(tx.feedback.upsert).not.toHaveBeenCalled();
    });
});

describe('LangfuseScores', () => {
    const realFetch = global.fetch;
    afterEach(() => {
        global.fetch = realFetch;
    });

    it('posts a 1/0 score on the trace, keyed so a new rating replaces the old', async () => {
        const fetchMock = jest.fn(async () => new Response('{}', { status: 200 }));
        global.fetch = fetchMock as unknown as typeof fetch;

        expect(await scores(true).score('q-1', false)).toBe(true);

        const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe('http://langfuse.test/api/public/scores');
        expect(JSON.parse(String(init.body))).toEqual({
            id: `q-1-${FEEDBACK_SCORE}`,
            traceId: 'q-1',
            name: FEEDBACK_SCORE,
            value: 0,
        });
        expect((init.headers as Record<string, string>)['Authorization']).toBe(
            `Basic ${Buffer.from('pk:sk').toString('base64')}`,
        );
    });

    it('does nothing without keys, and never throws when Langfuse fails', async () => {
        const fetchMock = jest.fn(async () => {
            throw new Error('down');
        });
        global.fetch = fetchMock as unknown as typeof fetch;
        expect(scores(false).enabled).toBe(false);
        expect(await scores(false).score('q-1', true)).toBe(false);
        expect(fetchMock).not.toHaveBeenCalled();
        expect(await scores(true).score('q-1', true)).toBe(false);
    });
});
