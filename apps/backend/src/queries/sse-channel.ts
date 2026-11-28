import { type ServerResponse } from 'node:http';
import { formatSse, SSE_PING } from './sse';

export const PING_INTERVAL_MS = 15_000;

/**
 * The server-sent event reply of one request. Headers go out on `open()`; a `: ping` comment
 * every 15 s keeps proxies from closing a quiet stream. `closedByClient` turns true when the
 * browser goes away before `end()`, and `onClientClose` callbacks run then.
 */
export class SseChannel {
    private pinger: NodeJS.Timeout | undefined;
    private ended = false;
    private clientGone = false;
    private readonly listeners: (() => void)[] = [];

    constructor(
        private readonly res: ServerResponse,
        private readonly pingMs = PING_INTERVAL_MS,
    ) {
        res.on('close', () => {
            this.stopPing();
            if (this.ended) return;
            this.clientGone = true;
            for (const listener of this.listeners.splice(0)) listener();
        });
    }

    get closedByClient(): boolean {
        return this.clientGone;
    }

    get isOpen(): boolean {
        return this.res.headersSent;
    }

    setHeader(name: string, value: string): void {
        if (!this.res.headersSent) this.res.setHeader(name, value);
    }

    onClientClose(listener: () => void): void {
        if (this.clientGone) listener();
        else this.listeners.push(listener);
    }

    open(): void {
        this.res.writeHead(200, {
            'Content-Type': 'text/event-stream; charset=utf-8',
            'Cache-Control': 'no-cache, no-transform',
            Connection: 'keep-alive',
            'X-Accel-Buffering': 'no',
        });
        this.res.flushHeaders();
        this.pinger = setInterval(() => this.write(SSE_PING), this.pingMs);
        this.pinger.unref();
    }

    send(event: string, payload: unknown): void {
        this.write(formatSse(event, payload));
    }

    end(): void {
        this.ended = true;
        this.stopPing();
        if (!this.res.writableEnded) this.res.end();
    }

    private write(text: string): void {
        if (!this.clientGone && !this.res.writableEnded) this.res.write(text);
    }

    private stopPing(): void {
        if (this.pinger) clearInterval(this.pinger);
        this.pinger = undefined;
    }
}
