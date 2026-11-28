import { formatSse, SseParser, SSE_PING } from './sse';

describe('SseParser', () => {
    it('yields events as their blocks complete, across chunks and CRLF line ends', () => {
        const parser = new SseParser();
        expect(parser.push('event: delta\ndata: {"text":"a"}\n\nevent: do')).toEqual([
            { event: 'delta', data: '{"text":"a"}' },
        ]);
        expect(parser.push('ne\r\ndata: {}\r\n\r\n')).toEqual([{ event: 'done', data: '{}' }]);
    });

    it('ignores comments and joins multi-line data', () => {
        const parser = new SseParser();
        expect(parser.push(`${SSE_PING}data: a\ndata: b\n\n`)).toEqual([
            { event: 'message', data: 'a\nb' },
        ]);
    });

    it('formats an event with a JSON payload', () => {
        expect(formatSse('done', { ok: true })).toBe('event: done\ndata: {"ok":true}\n\n');
    });
});
