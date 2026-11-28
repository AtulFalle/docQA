import { type AiServiceClient } from '../ai-service/ai-service.client';
import { type Principal } from '../auth/principal';
import {
    AiAnswerStream,
    AiServiceError,
    principalHeaders,
    toAnswerEvent,
} from './ai-answer.stream';

const principal: Principal = {
    tenantId: 't-1',
    userId: 'u-1',
    role: 'member',
    groupIds: ['g-1', 'g-2'],
};

function streamOf(...chunks: string[]): ReadableStream<Uint8Array> {
    const encoder = new TextEncoder();
    return new ReadableStream({
        start(controller) {
            for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
            controller.close();
        },
    });
}

function clientAnswering(response: Response): { client: AiServiceClient; calls: unknown[] } {
    const calls: unknown[] = [];
    const client = {
        POST: async (path: string, init: unknown) => {
            calls.push({ path, init });
            return { response };
        },
    } as unknown as AiServiceClient;
    return { client, calls };
}

async function collect<T>(events: AsyncIterable<T>): Promise<T[]> {
    const out: T[] = [];
    for await (const event of events) out.push(event);
    return out;
}

describe('AiAnswerStream', () => {
    it('sends the question, query id and principal, and yields parsed events', async () => {
        const body = streamOf(
            'event: delta\ndata: {"text":"Twen',
            'ty"}\n\nevent: done\ndata: {"answer":"Twenty [1]","abstained":false,',
            '"citations":[],"model":"fake-llm","prompt_version":"answer_v1","answer_id":"a-1"}\n\n',
        );
        const { client, calls } = clientAnswering(new Response(body, { status: 200 }));

        const events = await collect(
            new AiAnswerStream(client).answer(
                'Leave?',
                principal,
                'q-1',
                new AbortController().signal,
            ),
        );

        expect(events.map((e) => e.kind)).toEqual(['delta', 'done']);
        expect(events[0]).toEqual({ kind: 'delta', text: 'Twenty' });
        expect(calls).toEqual([
            {
                path: '/v1/query/stream',
                init: expect.objectContaining({
                    body: { question: 'Leave?', query_id: 'q-1' },
                    headers: principalHeaders(principal),
                    parseAs: 'stream',
                }),
            },
        ]);
    });

    it('throws AiServiceError when ai-api refuses before streaming', async () => {
        const { client } = clientAnswering(new Response('{}', { status: 401 }));
        const events = new AiAnswerStream(client).answer(
            'q',
            principal,
            'q-1',
            new AbortController().signal,
        );
        await expect(collect(events)).rejects.toEqual(new AiServiceError(401));
    });
});

describe('ai-api events and headers', () => {
    it('maps error events and skips unknown ones', () => {
        const error = { statusCode: 503, error: 'provider_unavailable', message: 'down' };
        expect(toAnswerEvent({ event: 'error', data: JSON.stringify(error) })).toEqual({
            kind: 'error',
            error,
        });
        expect(toAnswerEvent({ event: 'message', data: '{}' })).toBeUndefined();
    });

    it('passes the principal as the headers ai-api trusts locally', () => {
        expect(principalHeaders(principal)).toEqual({
            'X-Docqa-Tenant-Id': 't-1',
            'X-Docqa-User-Id': 'u-1',
            'X-Docqa-Group-Ids': 'g-1,g-2',
            'X-Docqa-Role': 'member',
        });
    });
});
