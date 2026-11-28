import { type Socket, connect } from 'node:net';

/** A reply from Redis: simple and bulk strings, integers, nil, or arrays of those. */
export type RedisReply = string | number | null | RedisReply[];

/** Redis answered with an error reply (`-ERR ...`). */
export class RedisReplyError extends Error {
    override readonly name = 'RedisReplyError';
}

interface Pending {
    resolve(reply: RedisReply): void;
    reject(err: Error): void;
}

interface Parsed {
    value: RedisReply | RedisReplyError;
    next: number;
}

const CRLF = '\r\n';

/** Encodes one command as a RESP array of bulk strings. */
export function encodeCommand(args: readonly (string | number)[]): Buffer {
    const parts = args.map((arg) => {
        const value = Buffer.from(String(arg), 'utf8');
        return Buffer.concat([Buffer.from(`$${value.length}${CRLF}`), value, Buffer.from(CRLF)]);
    });
    return Buffer.concat([Buffer.from(`*${args.length}${CRLF}`), ...parts]);
}

/**
 * Parses one RESP2 reply starting at `offset`. Returns undefined when `buffer` does not hold a
 * whole reply yet.
 */
export function parseReply(buffer: Buffer, offset = 0): Parsed | undefined {
    const end = buffer.indexOf(CRLF, offset);
    if (end < 0) return undefined;
    const type = String.fromCharCode(buffer[offset]);
    const line = buffer.toString('utf8', offset + 1, end);
    const next = end + 2;
    switch (type) {
        case '+':
            return { value: line, next };
        case '-':
            return { value: new RedisReplyError(line), next };
        case ':':
            return { value: Number(line), next };
        case '$':
            return parseBulk(buffer, Number(line), next);
        case '*':
            return parseArray(buffer, Number(line), next);
        default:
            throw new RedisReplyError(`unexpected reply type ${JSON.stringify(type)}`);
    }
}

function parseBulk(buffer: Buffer, length: number, start: number): Parsed | undefined {
    if (length < 0) return { value: null, next: start };
    if (buffer.length < start + length + 2) return undefined;
    return { value: buffer.toString('utf8', start, start + length), next: start + length + 2 };
}

function parseArray(buffer: Buffer, count: number, start: number): Parsed | undefined {
    if (count < 0) return { value: null, next: start };
    const items: RedisReply[] = [];
    let error: RedisReplyError | undefined;
    let next = start;
    for (let i = 0; i < count; i++) {
        const item = parseReply(buffer, next);
        if (item === undefined) return undefined;
        if (item.value instanceof RedisReplyError) error ??= item.value;
        else items.push(item.value);
        next = item.next;
    }
    return { value: error ?? items, next };
}

export interface RedisClientOptions {
    url: string;
    /** Fail a command, and drop the connection, when Redis does not answer in time. */
    commandTimeoutMs?: number;
}

/**
 * A small Redis client: one lazily opened connection, pipelined commands answered in order.
 * Enough for rate limits and idempotency keys (SET, GET, INCR, EXPIRE, DEL); it reconnects on
 * the next command after a failure.
 */
export class RedisClient {
    private socket: Socket | undefined;
    private connecting: Promise<Socket> | undefined;
    private buffer: Buffer = Buffer.alloc(0);
    private readonly pending: Pending[] = [];
    private readonly url: URL;
    private readonly timeoutMs: number;

    constructor(options: RedisClientOptions) {
        this.url = new URL(options.url);
        this.timeoutMs = options.commandTimeoutMs ?? 2000;
    }

    /** Sends one command and resolves with its reply; rejects on an error reply or timeout. */
    async command(...args: (string | number)[]): Promise<RedisReply> {
        const socket = await this.connection();
        return new Promise<RedisReply>((resolve, reject) => {
            const timer = setTimeout(() => {
                this.fail(
                    new Error(`redis: no reply to ${String(args[0])} within ${this.timeoutMs} ms`),
                );
            }, this.timeoutMs);
            this.pending.push({
                resolve: (reply) => {
                    clearTimeout(timer);
                    resolve(reply);
                },
                reject: (err) => {
                    clearTimeout(timer);
                    reject(err);
                },
            });
            socket.write(encodeCommand(args));
        });
    }

    /** Closes the connection. Commands still waiting fail. */
    async quit(): Promise<void> {
        const socket = this.socket;
        this.socket = undefined;
        this.rejectAll(new Error('redis: client closed'));
        if (!socket || socket.destroyed) return;
        await new Promise<void>((done) => {
            const force = setTimeout(() => socket.destroy(), 1000);
            socket.once('close', () => {
                clearTimeout(force);
                done();
            });
            socket.end();
        });
    }

    private connection(): Promise<Socket> {
        if (this.socket) return Promise.resolve(this.socket);
        this.connecting ??= this.open().finally(() => (this.connecting = undefined));
        return this.connecting;
    }

    private async open(): Promise<Socket> {
        const port = Number(this.url.port || 6379);
        const socket = await new Promise<Socket>((resolve, reject) => {
            const s = connect({ host: this.url.hostname, port }, () => resolve(s));
            s.once('error', reject);
        });
        // Events of a socket that was already replaced must not touch the current one.
        const current = (): boolean => this.socket === socket;
        socket.on('data', (chunk: Buffer) => current() && this.onData(chunk));
        socket.on('error', (err) => current() && this.fail(err));
        socket.on('close', () => current() && this.fail(new Error('redis: connection closed')));
        socket.setNoDelay(true);
        this.socket = socket;
        await this.handshake();
        return socket;
    }

    private async handshake(): Promise<void> {
        const password = decodeURIComponent(this.url.password);
        if (password) {
            const user = decodeURIComponent(this.url.username);
            await this.sendRaw(user ? ['AUTH', user, password] : ['AUTH', password]);
        }
        const db = this.url.pathname.replace('/', '');
        if (db && db !== '0') await this.sendRaw(['SELECT', db]);
    }

    private sendRaw(args: string[]): Promise<RedisReply> {
        return new Promise<RedisReply>((resolve, reject) => {
            this.pending.push({ resolve, reject });
            this.socket?.write(encodeCommand(args));
        });
    }

    private onData(chunk: Buffer): void {
        this.buffer = Buffer.concat([this.buffer, chunk]);
        let parsed = parseReply(this.buffer);
        while (parsed !== undefined) {
            this.buffer = this.buffer.subarray(parsed.next);
            const waiter = this.pending.shift();
            if (parsed.value instanceof RedisReplyError) waiter?.reject(parsed.value);
            else waiter?.resolve(parsed.value);
            parsed = this.buffer.length > 0 ? parseReply(this.buffer) : undefined;
        }
    }

    private fail(err: Error): void {
        const socket = this.socket;
        this.socket = undefined;
        socket?.destroy();
        this.rejectAll(err);
    }

    private rejectAll(err: Error): void {
        this.buffer = Buffer.alloc(0);
        for (const waiter of this.pending.splice(0)) waiter.reject(err);
    }
}
