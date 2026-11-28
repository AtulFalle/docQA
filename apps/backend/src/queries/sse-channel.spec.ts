import { EventEmitter } from 'node:events';
import { type ServerResponse } from 'node:http';
import { SseChannel } from './sse-channel';

class FakeResponse extends EventEmitter {
    headersSent = false;
    writableEnded = false;
    status = 0;
    headers: Record<string, string> = {};
    written: string[] = [];

    setHeader(name: string, value: string): void {
        this.headers[name] = value;
    }
    writeHead(status: number, headers: Record<string, string>): void {
        this.status = status;
        Object.assign(this.headers, headers);
        this.headersSent = true;
    }
    flushHeaders(): void {
        return undefined;
    }
    write(text: string): boolean {
        this.written.push(text);
        return true;
    }
    end(): void {
        this.writableEnded = true;
        this.emit('close');
    }
}

function channel(pingMs = 1000): { res: FakeResponse; sse: SseChannel } {
    const res = new FakeResponse();
    return { res, sse: new SseChannel(res as unknown as ServerResponse, pingMs) };
}

describe('SseChannel', () => {
    afterEach(() => jest.useRealTimers());

    it('opens an event stream and sends events', () => {
        const { res, sse } = channel();
        sse.setHeader('Retry-After', '3');
        sse.open();
        sse.send('delta', { text: 'hi' });
        sse.end();
        expect(res.status).toBe(200);
        expect(res.headers['Content-Type']).toBe('text/event-stream; charset=utf-8');
        expect(res.headers['X-Accel-Buffering']).toBe('no');
        expect(res.written).toEqual(['event: delta\ndata: {"text":"hi"}\n\n']);
        expect(sse.closedByClient).toBe(false);
    });

    it('pings while open', () => {
        jest.useFakeTimers();
        const { res, sse } = channel(100);
        sse.open();
        jest.advanceTimersByTime(250);
        expect(res.written).toEqual([': ping\n\n', ': ping\n\n']);
        sse.end();
        jest.advanceTimersByTime(250);
        expect(res.written.length).toBe(2);
    });

    it('notices the client leaving and stops writing', () => {
        const { res, sse } = channel();
        const left = jest.fn();
        sse.onClientClose(left);
        sse.open();
        res.emit('close');
        sse.send('delta', { text: 'lost' });
        expect(left).toHaveBeenCalledTimes(1);
        expect(sse.closedByClient).toBe(true);
        expect(res.written).toEqual([]);
    });
});
