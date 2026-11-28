/** One server-sent event: its name and its data lines joined with newlines. */
export interface ServerSentEvent {
    event: string;
    data: string;
}

/**
 * Incremental parser for a text/event-stream body. Feed it chunks as they arrive; it returns the
 * events completed so far. Comments (`: ping`) and unnamed fields are ignored; an event without
 * an `event:` line is named `message`, as in the browser's EventSource.
 */
export class SseParser {
    private buffer = '';

    push(chunk: string): ServerSentEvent[] {
        this.buffer += chunk.replace(/\r\n?/g, '\n');
        const events: ServerSentEvent[] = [];
        let end = this.buffer.indexOf('\n\n');
        while (end >= 0) {
            const block = this.buffer.slice(0, end);
            this.buffer = this.buffer.slice(end + 2);
            const parsed = parseBlock(block);
            if (parsed) events.push(parsed);
            end = this.buffer.indexOf('\n\n');
        }
        return events;
    }
}

function parseBlock(block: string): ServerSentEvent | undefined {
    let event = 'message';
    const data: string[] = [];
    for (const line of block.split('\n')) {
        if (line === '' || line.startsWith(':')) continue;
        const colon = line.indexOf(':');
        const field = colon < 0 ? line : line.slice(0, colon);
        const value = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '');
        if (field === 'event') event = value;
        else if (field === 'data') data.push(value);
    }
    return data.length > 0 ? { event, data: data.join('\n') } : undefined;
}

/** Formats one event with a JSON payload. */
export function formatSse(event: string, payload: unknown): string {
    return `event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`;
}

/** A comment line: keeps proxies and the browser from closing an idle stream. */
export const SSE_PING = ': ping\n\n';
