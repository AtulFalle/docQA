import { Injectable } from '@nestjs/common';
import { type AnswerCitation, type QueryAnswer, type QueryStatus } from '@docqa/contracts';
import { type Principal, aclPrincipals } from '../auth/principal';
import { type Prisma } from '../generated/prisma/client';
import { PrismaService } from '../prisma/prisma.service';
import { type AiAnswer } from './ai-answer.stream';

export const UNTITLED = 'Untitled document';

/** Timings of one answer, in milliseconds. */
export interface AnswerTimings {
    latencyMs: number;
    timeToFirstTokenMs?: number;
}

/** A stored query as an Idempotency-Key replay sees it. */
export type StoredQuery =
    | { status: 'pending' | 'failed' }
    | { status: 'answered' | 'no_answer'; answer: QueryAnswer };

/**
 * The `queries` rows the backend owns (ADR 0006 §4.2): it creates the row, ai-api stores the
 * answer for it, and the backend records the outcome and timings. Every call runs with the
 * principal's tenant set for RLS.
 */
@Injectable()
export class QueryStore {
    constructor(private readonly prisma: PrismaService) {}

    async create(
        principal: Principal,
        question: string,
        ids: { requestId: string; traceId?: string },
    ): Promise<string> {
        const row = await this.prisma.withTenant(
            principal.tenantId,
            (tx) =>
                tx.query.create({
                    data: {
                        tenantId: principal.tenantId,
                        userId: principal.userId,
                        question,
                        source: 'user',
                        aclPrincipals: aclPrincipals(principal),
                        status: 'pending',
                        requestId: ids.requestId,
                        traceId: ids.traceId,
                    },
                    select: { id: true },
                }),
            { userId: principal.userId, requestId: ids.requestId },
        );
        return row.id;
    }

    /** Records the answer's outcome and returns it with document titles on the citations. */
    async finish(
        principal: Principal,
        queryId: string,
        answer: AiAnswer,
        timings: AnswerTimings,
    ): Promise<QueryAnswer> {
        const status: QueryStatus = answer.abstained ? 'no_answer' : 'answered';
        const titles = await this.prisma.withTenant(principal.tenantId, async (tx) => {
            await tx.query.update({
                where: { id: queryId },
                data: {
                    status,
                    latencyMs: Math.round(timings.latencyMs),
                    timeToFirstTokenMs: roundOrNull(timings.timeToFirstTokenMs),
                    langfuseTraceId: queryId,
                },
            });
            return documentTitles(
                tx,
                principal.tenantId,
                answer.citations.map((c) => c.document_id),
            );
        });
        return toQueryAnswer(queryId, answer, titles);
    }

    /** Marks a query failed (provider error, timeout, or the client left). */
    async fail(principal: Principal, queryId: string, latencyMs: number): Promise<void> {
        await this.prisma.withTenant(principal.tenantId, (tx) =>
            tx.query.update({
                where: { id: queryId },
                data: {
                    status: 'failed',
                    latencyMs: Math.round(latencyMs),
                    langfuseTraceId: queryId,
                },
            }),
        );
    }

    /** A query of this user with its latest answer, for an Idempotency-Key replay. */
    async load(principal: Principal, queryId: string): Promise<StoredQuery | undefined> {
        return this.prisma.withTenant(
            principal.tenantId,
            async (tx): Promise<StoredQuery | undefined> => {
                const query = await tx.query.findFirst({
                    where: { id: queryId, userId: principal.userId },
                    select: {
                        status: true,
                        answers: {
                            orderBy: { createdAt: 'desc' },
                            take: 1,
                            include: { citations: { orderBy: { ordinal: 'asc' } } },
                        },
                    },
                });
                if (!query) return undefined;
                const [answer] = query.answers;
                const done = query.status === 'answered' || query.status === 'no_answer';
                if (!answer || !done) {
                    return { status: query.status === 'failed' ? 'failed' : 'pending' };
                }
                const titles = await documentTitles(
                    tx,
                    principal.tenantId,
                    answer.citations.map((c) => c.documentId),
                );
                return {
                    status: query.status === 'no_answer' ? 'no_answer' : 'answered',
                    answer: storedAnswer(queryId, answer, titles),
                };
            },
        );
    }
}

type StoredAnswerRow = {
    id: string;
    text: string;
    model: string;
    promptVersion: string;
    citations: {
        ordinal: number;
        documentId: string;
        documentVersionId: string;
        chunkId: string;
        pageStart: number | null;
        pageEnd: number | null;
        quote: string;
        score: number | null;
    }[];
};

async function documentTitles(
    tx: Prisma.TransactionClient,
    tenantId: string,
    documentIds: string[],
): Promise<Map<string, string>> {
    const documents = await tx.document.findMany({
        where: { tenantId, id: { in: [...new Set(documentIds)] } },
        select: { id: true, title: true },
    });
    return new Map(documents.map((d) => [d.id, d.title]));
}

function storedAnswer(
    queryId: string,
    answer: StoredAnswerRow,
    titles: ReadonlyMap<string, string>,
): QueryAnswer {
    return {
        queryId,
        answerId: answer.id,
        answer: answer.text,
        abstained: answer.citations.length === 0,
        model: answer.model,
        promptVersion: answer.promptVersion,
        citations: answer.citations.map((c) => ({
            ordinal: c.ordinal,
            documentId: c.documentId,
            documentTitle: titles.get(c.documentId) ?? UNTITLED,
            documentVersionId: c.documentVersionId,
            chunkId: c.chunkId,
            ...optionalPages(c.pageStart, c.pageEnd),
            quote: c.quote,
            ...(c.score !== null && { score: c.score }),
        })),
    };
}

/** Maps ai-api's answer to the public model, adding document titles. */
export function toQueryAnswer(
    queryId: string,
    answer: AiAnswer,
    titles: ReadonlyMap<string, string>,
): QueryAnswer {
    return {
        queryId,
        answerId: answer.answer_id ?? '',
        answer: answer.answer,
        abstained: answer.abstained,
        model: answer.model,
        promptVersion: answer.prompt_version,
        citations: answer.citations.map(
            (c): AnswerCitation => ({
                ordinal: c.ordinal,
                documentId: c.document_id,
                documentTitle: titles.get(c.document_id) ?? UNTITLED,
                documentVersionId: c.document_version_id,
                chunkId: c.chunk_id,
                ...optionalPages(c.page_start, c.page_end),
                quote: c.quote ?? '',
                ...(c.score !== null && c.score !== undefined && { score: c.score }),
            }),
        ),
    };
}

function optionalPages(
    start: number | null | undefined,
    end: number | null | undefined,
): Pick<AnswerCitation, 'pageStart' | 'pageEnd'> {
    return {
        ...(start !== null && start !== undefined && { pageStart: start }),
        ...(end !== null && end !== undefined && { pageEnd: end }),
    };
}

function roundOrNull(value: number | undefined): number | null {
    return value === undefined ? null : Math.round(value);
}
