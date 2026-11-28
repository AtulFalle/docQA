import { type AddressInfo, createServer, type Server } from 'node:net';
import { encodeCommand, parseReply, RedisClient, RedisReplyError } from './redis.client';

/** A tiny Redis stand-in: INCR, SET [NX], GET; replies are written 3 bytes at a time. */
function fakeRedis(): Promise<{ server: Server; url: string; seen: string[][] }> {
    const store = new Map<string, string>();
    const seen: string[][] = [];
    const server = createServer((socket) => {
        let buffer = Buffer.alloc(0);
        socket.on('data', (data) => {
            buffer = Buffer.concat([buffer, data]);
            for (let parsed = parseReply(buffer); parsed; parsed = parseReply(buffer)) {
                buffer = buffer.subarray(parsed.next);
                const [command, key, value, ...flags] = parsed.value as string[];
                seen.push([command, key]);
                const reply = answer(store, command, key, value, flags);
                for (let i = 0; i < reply.length; i += 3) socket.write(reply.subarray(i, i + 3));
            }
        });
    });
    return new Promise((resolve) =>
        server.listen(0, '127.0.0.1', () => {
            const { port } = server.address() as AddressInfo;
            resolve({ server, url: `redis://127.0.0.1:${port}/0`, seen });
        }),
    );
}

function answer(
    store: Map<string, string>,
    command: string,
    key: string,
    value: string,
    flags: string[],
): Buffer {
    if (command === 'INCR') {
        const next = Number(store.get(key) ?? 0) + 1;
        store.set(key, String(next));
        return Buffer.from(`:${next}\r\n`);
    }
    if (command === 'SET') {
        if (flags.includes('NX') && store.has(key)) return Buffer.from('$-1\r\n');
        store.set(key, value);
        return Buffer.from('+OK\r\n');
    }
    if (command === 'GET') {
        const found = store.get(key);
        if (found === undefined) return Buffer.from('$-1\r\n');
        return Buffer.from(`$${Buffer.byteLength(found)}\r\n${found}\r\n`);
    }
    return Buffer.from('-ERR unknown command\r\n');
}

describe('RedisClient', () => {
    let redis: Awaited<ReturnType<typeof fakeRedis>>;
    let client: RedisClient;

    beforeEach(async () => {
        redis = await fakeRedis();
        client = new RedisClient({ url: redis.url, commandTimeoutMs: 1000 });
    });

    afterEach(async () => {
        await client.quit();
        await new Promise((done) => redis.server.close(done));
    });

    it('answers pipelined commands in order, across split replies', async () => {
        const replies = await Promise.all([
            client.command('INCR', 'n'),
            client.command('INCR', 'n'),
            client.command('SET', 'k', 'é', 'NX'),
            client.command('SET', 'k', 'other', 'NX'),
            client.command('GET', 'k'),
            client.command('GET', 'missing'),
        ]);
        expect(replies).toEqual([1, 2, 'OK', null, 'é', null]);
    });

    it('rejects on an error reply and keeps working', async () => {
        await expect(client.command('NOPE')).rejects.toBeInstanceOf(RedisReplyError);
        expect(await client.command('INCR', 'after')).toBe(1);
    });

    it('fails waiting commands when closed, and reconnects on the next command', async () => {
        await client.command('INCR', 'a');
        await client.quit();
        expect(await client.command('INCR', 'a')).toBe(2);
    });

    it('fails fast when Redis is unreachable', async () => {
        const down = new RedisClient({ url: 'redis://127.0.0.1:1/0' });
        await expect(down.command('GET', 'x')).rejects.toThrow();
    });
});

describe('RESP encoding', () => {
    it('encodes a command as an array of bulk strings', () => {
        expect(encodeCommand(['SET', 'k', 1]).toString()).toBe(
            '*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\n1\r\n',
        );
    });

    it('waits for a whole reply', () => {
        expect(parseReply(Buffer.from('$5\r\nhel'))).toBeUndefined();
        expect(parseReply(Buffer.from('*2\r\n:1\r\n'))).toBeUndefined();
    });

    it('parses arrays and nil arrays', () => {
        expect(parseReply(Buffer.from('*2\r\n:1\r\n$1\r\nx\r\n'))?.value).toEqual([1, 'x']);
        expect(parseReply(Buffer.from('*-1\r\n'))?.value).toBeNull();
    });
});
