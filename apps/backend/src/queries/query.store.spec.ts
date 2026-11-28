import { type Principal } from '../auth/principal';
import { type PrismaService } from '../prisma/prisma.service';
import { type AiAnswer } from './ai-answer.stream';
import { QueryStore, toQueryAnswer, UNTITLED } from './query.store';

const principal: Principal = {
    tenantId: 't-1',
    userId: 'u-1',
    role: 'member',
    groupIds: ['g-2', 'g-1'],
};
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
            page_end: null,
            quote: 'q',
            score: null,
        },
        {
            ordinal: 2,
            chunk_id: 'c-2',
            document_id: 'd-9',
            document_version_id: 'v-9',
            quote: null,
        },
    ],
};

function fakePrisma(tx: Record<string, Record<string, jest.Mock>>) {
    const withTenant = jest.fn(async (_tenant: string, fn: (t: unknown) => Promise<unknown>) =>
        fn(tx),
    );
    return { prisma: { withTenant } as unknown as PrismaService, withTenant };
}

describe('toQueryAnswer', () => {
    it('maps ai-api fields and adds titles, with a fallback for unknown documents', () => {
        const result = toQueryAnswer('q-1', aiAnswer, new Map([['d-1', 'Leave policy']]));
        expect(result).toEqual({
            queryId: 'q-1',
            answerId: 'a-1',
            answer: 'Twenty days [1].',
            abstained: false,
            model: 'fake-llm',
            promptVersion: 'answer_v1',
            citations: [
                {
                    ordinal: 1,
                    documentId: 'd-1',
                    documentTitle: 'Leave policy',
                    documentVersionId: 'v-1',
                    chunkId: 'c-1',
                    pageStart: 2,
                    quote: 'q',
                },
                {
                    ordinal: 2,
                    documentId: 'd-9',
                    documentTitle: UNTITLED,
                    documentVersionId: 'v-9',
                    chunkId: 'c-2',
                    quote: '',
                },
            ],
        });
    });
});

describe('QueryStore', () => {
    it('creates a pending query with the principal set, inside the tenant', async () => {
        const create = jest.fn(async () => ({ id: 'q-1' }));
        const { prisma, withTenant } = fakePrisma({ query: { create } });

        const id = await new QueryStore(prisma).create(principal, 'Leave?', {
            requestId: 'req-1',
            traceId: 'abc',
        });

        expect(id).toBe('q-1');
        expect(withTenant).toHaveBeenCalledWith('t-1', expect.any(Function), {
            userId: 'u-1',
            requestId: 'req-1',
        });
        expect(create).toHaveBeenCalledWith(
            expect.objectContaining({
                data: expect.objectContaining({
                    status: 'pending',
                    source: 'user',
                    aclPrincipals: ['t', 'u:u-1', 'g:g-1', 'g:g-2'],
                    traceId: 'abc',
                }),
            }),
        );
    });

    it('records the outcome and timings, and keys the Langfuse trace by query id', async () => {
        const update = jest.fn(async () => ({}));
        const findMany = jest.fn(async () => [{ id: 'd-1', title: 'Leave policy' }]);
        const { prisma } = fakePrisma({ query: { update }, document: { findMany } });

        const result = await new QueryStore(prisma).finish(principal, 'q-1', aiAnswer, {
            latencyMs: 812.4,
            timeToFirstTokenMs: 95.6,
        });

        expect(update).toHaveBeenCalledWith({
            where: { id: 'q-1' },
            data: {
                status: 'answered',
                latencyMs: 812,
                timeToFirstTokenMs: 96,
                langfuseTraceId: 'q-1',
            },
        });
        expect(result.citations[0].documentTitle).toBe('Leave policy');
    });

    it('marks an abstention as no_answer', async () => {
        const update = jest.fn(async () => ({}));
        const { prisma } = fakePrisma({
            query: { update },
            document: { findMany: jest.fn(async () => []) },
        });
        await new QueryStore(prisma).finish(
            principal,
            'q-1',
            { ...aiAnswer, abstained: true, citations: [] },
            { latencyMs: 10 },
        );
        expect(update).toHaveBeenCalledWith(
            expect.objectContaining({
                data: expect.objectContaining({ status: 'no_answer', timeToFirstTokenMs: null }),
            }),
        );
    });

    it('marks a query failed', async () => {
        const update = jest.fn(async () => ({}));
        const { prisma } = fakePrisma({ query: { update } });
        await new QueryStore(prisma).fail(principal, 'q-1', 1500.2);
        expect(update).toHaveBeenCalledWith({
            where: { id: 'q-1' },
            data: { status: 'failed', latencyMs: 1500, langfuseTraceId: 'q-1' },
        });
    });

    describe('load', () => {
        const row = {
            id: 'a-1',
            text: 'Twenty days [1].',
            model: 'fake-llm',
            promptVersion: 'answer_v1',
            citations: [
                {
                    ordinal: 1,
                    documentId: 'd-1',
                    documentVersionId: 'v-1',
                    chunkId: 'c-1',
                    pageStart: 2,
                    pageEnd: 2,
                    quote: 'q',
                    score: 0.7,
                },
            ],
        };

        it('returns an answered query with its stored answer', async () => {
            const findFirst = jest.fn(async () => ({ status: 'answered', answers: [row] }));
            const findMany = jest.fn(async () => [{ id: 'd-1', title: 'Leave policy' }]);
            const { prisma } = fakePrisma({ query: { findFirst }, document: { findMany } });

            const stored = await new QueryStore(prisma).load(principal, 'q-1');

            expect(stored).toEqual({
                status: 'answered',
                answer: expect.objectContaining({
                    answerId: 'a-1',
                    abstained: false,
                    citations: [
                        expect.objectContaining({
                            documentTitle: 'Leave policy',
                            pageStart: 2,
                            pageEnd: 2,
                            score: 0.7,
                        }),
                    ],
                }),
            });
            expect(findFirst).toHaveBeenCalledWith(
                expect.objectContaining({ where: { id: 'q-1', userId: 'u-1' } }),
            );
        });

        it('reports pending, failed and missing queries', async () => {
            const findFirst = jest
                .fn()
                .mockResolvedValueOnce({ status: 'pending', answers: [] })
                .mockResolvedValueOnce({ status: 'failed', answers: [] })
                .mockResolvedValueOnce(null);
            const { prisma } = fakePrisma({ query: { findFirst } });
            const store = new QueryStore(prisma);
            expect(await store.load(principal, 'q')).toEqual({ status: 'pending' });
            expect(await store.load(principal, 'q')).toEqual({ status: 'failed' });
            expect(await store.load(principal, 'q')).toBeUndefined();
        });
    });
});
