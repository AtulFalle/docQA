import { PART_CONCURRENCY, PartUrlExpiredError, uploadParts } from './part-uploader';

function parts(count: number): { partNumber: number; url: string }[] {
    return Array.from({ length: count }, (_, i) => ({
        partNumber: i + 1,
        url: `/docqa-raw/p${i + 1}`,
    }));
}

function reply(status: number): Response {
    return new Response(null, { status });
}

describe('uploadParts', () => {
    it('sends each part slice to its URL and reports its size', async () => {
        const file = new Blob(['abcdefghij']);
        const seen: { url: string; size: number }[] = [];
        const done: number[] = [];
        const fetchFn = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
            seen.push({ url: String(url), size: (init?.body as Blob).size });
            return reply(200);
        });

        await uploadParts({
            file,
            partSizeBytes: 4,
            parts: parts(3),
            onPartDone: (bytes) => done.push(bytes),
            signal: new AbortController().signal,
            fetchFn,
        });

        expect(seen.sort((a, b) => a.url.localeCompare(b.url))).toEqual([
            { url: '/docqa-raw/p1', size: 4 },
            { url: '/docqa-raw/p2', size: 4 },
            { url: '/docqa-raw/p3', size: 2 },
        ]);
        expect(done.reduce((a, b) => a + b, 0)).toBe(10);
        expect(fetchFn.mock.calls.every(([, init]) => init?.method === 'PUT')).toBe(true);
    });

    it(`sends at most ${PART_CONCURRENCY} parts at once`, async () => {
        let inFlight = 0;
        let peak = 0;
        const fetchFn = vi.fn(async () => {
            inFlight++;
            peak = Math.max(peak, inFlight);
            await new Promise((r) => setTimeout(r, 1));
            inFlight--;
            return reply(200);
        });

        await uploadParts({
            file: new Blob(['x'.repeat(20)]),
            partSizeBytes: 2,
            parts: parts(10),
            onPartDone: () => undefined,
            signal: new AbortController().signal,
            fetchFn,
        });

        expect(peak).toBe(PART_CONCURRENCY);
    });

    it('retries a part after a server error', async () => {
        const fetchFn = vi
            .fn<typeof fetch>()
            .mockResolvedValueOnce(reply(503))
            .mockResolvedValueOnce(reply(200));
        vi.useFakeTimers();
        const done = uploadParts({
            file: new Blob(['ab']),
            partSizeBytes: 2,
            parts: parts(1),
            onPartDone: () => undefined,
            signal: new AbortController().signal,
            fetchFn,
        });
        await vi.runAllTimersAsync();
        await done;
        vi.useRealTimers();

        expect(fetchFn).toHaveBeenCalledTimes(2);
    });

    it('reports expired URLs so the caller can fetch fresh ones', async () => {
        await expect(
            uploadParts({
                file: new Blob(['ab']),
                partSizeBytes: 2,
                parts: parts(1),
                onPartDone: () => undefined,
                signal: new AbortController().signal,
                fetchFn: async () => reply(403),
            }),
        ).rejects.toBeInstanceOf(PartUrlExpiredError);
    });

    it('stops when cancelled', async () => {
        const abort = new AbortController();
        abort.abort();
        await expect(
            uploadParts({
                file: new Blob(['ab']),
                partSizeBytes: 2,
                parts: parts(1),
                onPartDone: () => undefined,
                signal: abort.signal,
                fetchFn: async () => reply(200),
            }),
        ).rejects.toBeDefined();
    });
});
