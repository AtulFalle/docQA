import {
    type AnswerDeltaEvent,
    type ApiErrorResponse,
    type QueryAnswer,
    type QueryStartedEvent,
} from '@docqa/contracts';
import { Observable } from 'rxjs';

/** One step of an answer stream from `QUERY /api/v1/queries`. */
export type QueryStreamUpdate =
    | { kind: 'started'; started: QueryStartedEvent }
    | { kind: 'delta'; text: string }
    | { kind: 'done'; answer: QueryAnswer }
    | { kind: 'failed'; error: ApiErrorResponse };

/** The request was refused before streaming (400, 401, 409, 429...). */
export class QueryRequestError extends Error {
    override readonly name = 'QueryRequestError';

    constructor(
        readonly status: number,
        readonly body: ApiErrorResponse | undefined,
        readonly requestId: string | undefined,
    ) {
        super(body?.message ?? `HTTP ${status}`);
    }
}

interface RawEvent {
    event: string;
    data: string;
}

/** Splits a text/event-stream into events; keeps an incomplete event for the next chunk. */
export function splitEvents(buffer: string): { events: RawEvent[]; rest: string } {
    const blocks = buffer.replace(/\r\n?/g, '\n').split('\n\n');
    const rest = blocks.pop() ?? '';
    const events: RawEvent[] = [];
    for (const block of blocks) {
        let event = 'message';
        const data: string[] = [];
        for (const line of block.split('\n')) {
            if (line.startsWith('event:')) event = line.slice(6).trim();
            else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
        }
        if (data.length > 0) events.push({ event, data: data.join('\n') });
    }
    return { events, rest };
}

/** Maps a raw event to an update; unknown events (and pings) give undefined. */
export function toUpdate(raw: RawEvent): QueryStreamUpdate | undefined {
    const data: unknown = JSON.parse(raw.data);
    switch (raw.event) {
        case 'query':
            return { kind: 'started', started: data as QueryStartedEvent };
        case 'delta':
            return { kind: 'delta', text: (data as AnswerDeltaEvent).text };
        case 'done':
            return { kind: 'done', answer: data as QueryAnswer };
        case 'error':
            return { kind: 'failed', error: data as ApiErrorResponse };
        default:
            return undefined;
    }
}

/**
 * Sends `request` and emits the answer stream's updates. Unsubscribing aborts the request, which
 * the backend sees as the browser leaving and passes on to ai-api.
 */
export function queryStream(url: string, init: RequestInit): Observable<QueryStreamUpdate> {
    return new Observable<QueryStreamUpdate>((subscriber) => {
        const abort = new AbortController();
        const run = async (): Promise<void> => {
            const response = await fetch(url, { ...init, signal: abort.signal });
            if (!response.ok || !response.body) throw await requestError(response);
            const reader = response.body.getReader();
            const decoder = new TextDecoder();
            let buffer = '';
            for (let chunk = await reader.read(); !chunk.done; chunk = await reader.read()) {
                const split = splitEvents(buffer + decoder.decode(chunk.value, { stream: true }));
                buffer = split.rest;
                for (const raw of split.events) {
                    const update = toUpdate(raw);
                    if (update) subscriber.next(update);
                }
            }
        };
        run().then(
            () => subscriber.complete(),
            (err: unknown) => {
                if (!abort.signal.aborted) subscriber.error(err);
            },
        );
        return () => abort.abort();
    });
}

async function requestError(response: Response): Promise<QueryRequestError> {
    const requestId = response.headers.get('X-Request-ID') ?? undefined;
    let body: ApiErrorResponse | undefined;
    try {
        body = (await response.json()) as ApiErrorResponse;
    } catch {
        body = undefined;
    }
    return new QueryRequestError(response.status, body, body?.requestId ?? requestId);
}
