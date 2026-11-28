import { firstValueFrom, toArray } from 'rxjs';
import {
    QueryRequestError,
    type QueryStreamUpdate,
    queryStream,
    splitEvents,
    toUpdate,
} from './query-stream';

function sseResponse(...chunks: string[]): Response {
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
        start(controller) {
            for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
            controller.close();
        },
    });
    return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

describe('splitEvents', () => {
    it('returns whole events and keeps the unfinished rest', () => {
        const { events, rest } = splitEvents(
            'event: delta\ndata: {"text":"a"}\n\n: ping\n\nevent: do',
        );
        expect(events).toEqual([{ event: 'delta', data: '{"text":"a"}' }]);
        expect(rest).toBe('event: do');
    });
});

describe('toUpdate', () => {
    it('maps each event and ignores unknown ones', () => {
        expect(toUpdate({ event: 'delta', data: '{"text":"x"}' })).toEqual({
            kind: 'delta',
            text: 'x',
        });
        expect(
            toUpdate({ event: 'error', data: '{"statusCode":502,"error":"e","message":"m"}' })
                ?.kind,
        ).toBe('failed');
        expect(toUpdate({ event: 'other', data: '{}' })).toBeUndefined();
    });
});

describe('queryStream', () => {
    afterEach(() => vi.restoreAllMocks());

    it('emits updates across chunk boundaries and completes', async () => {
        const fetchMock = vi
            .spyOn(globalThis, 'fetch')
            .mockResolvedValue(
                sseResponse(
                    'event: query\ndata: {"queryId":"q","requestId":"r","replayed":false}\n\nevent: del',
                    'ta\ndata: {"text":"Hi"}\n\nevent: done\ndata: {"queryId":"q","answerId":"a","answer":"Hi",',
                    '"abstained":false,"citations":[],"model":"m","promptVersion":"p"}\n\n',
                ),
            );

        const updates = await firstValueFrom(
            queryStream('/api/v1/queries', { method: 'QUERY' }).pipe(toArray()),
        );

        expect(updates.map((u: QueryStreamUpdate) => u.kind)).toEqual(['started', 'delta', 'done']);
        expect(fetchMock).toHaveBeenCalledWith(
            '/api/v1/queries',
            expect.objectContaining({ method: 'QUERY' }),
        );
    });

    it('fails with the error envelope when the request is refused', async () => {
        vi.spyOn(globalThis, 'fetch').mockResolvedValue(
            new Response(
                JSON.stringify({
                    statusCode: 429,
                    error: 'rate_limited',
                    message: 'slow down',
                    requestId: 'r-1',
                }),
                {
                    status: 429,
                },
            ),
        );
        const error = await firstValueFrom(queryStream('/q', {})).catch((err: unknown) => err);
        expect(error).toBeInstanceOf(QueryRequestError);
        expect((error as QueryRequestError).status).toBe(429);
        expect((error as QueryRequestError).requestId).toBe('r-1');
    });

    it('aborts the request when unsubscribed', () => {
        let signal: AbortSignal | undefined;
        vi.spyOn(globalThis, 'fetch').mockImplementation((_url, init) => {
            signal = init?.signal ?? undefined;
            return new Promise<Response>(() => undefined);
        });
        queryStream('/q', {}).subscribe().unsubscribe();
        expect(signal?.aborted).toBe(true);
    });
});
