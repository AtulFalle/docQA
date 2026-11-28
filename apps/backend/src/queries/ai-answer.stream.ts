import { Inject, Injectable } from '@nestjs/common';
import { type AiApi, type ApiErrorResponse } from '@docqa/contracts';
import { AI_SERVICE_CLIENT, type AiServiceClient } from '../ai-service/ai-service.client';
import { type Principal } from '../auth/principal';
import { SseParser, type ServerSentEvent } from './sse';

export type AiAnswer = AiApi.components['schemas']['QueryResponse'];

/** What ai-api's answer stream yields, already parsed. */
export type AiAnswerEvent =
    | { kind: 'delta'; text: string }
    | { kind: 'done'; answer: AiAnswer }
    | { kind: 'error'; error: ApiErrorResponse };

/** ai-api refused the request before streaming (bad principal headers, validation, outage). */
export class AiServiceError extends Error {
    override readonly name = 'AiServiceError';

    constructor(readonly status: number) {
        super(`ai-api answered HTTP ${status}`);
    }
}

/** The principal headers ai-api trusts with DOCQA_INTERNAL_AUTH=dev_headers (local only). */
export function principalHeaders(principal: Principal): Record<string, string> {
    return {
        'X-Docqa-Tenant-Id': principal.tenantId,
        'X-Docqa-User-Id': principal.userId,
        'X-Docqa-Group-Ids': principal.groupIds.join(','),
        'X-Docqa-Role': principal.role,
    };
}

/** Turns one server-sent event from ai-api into an AiAnswerEvent; unknown events are skipped. */
export function toAnswerEvent(event: ServerSentEvent): AiAnswerEvent | undefined {
    const data: unknown = JSON.parse(event.data);
    switch (event.event) {
        case 'delta':
            return { kind: 'delta', text: String((data as { text?: unknown }).text ?? '') };
        case 'done':
            return { kind: 'done', answer: data as AiAnswer };
        case 'error':
            return { kind: 'error', error: data as ApiErrorResponse };
        default:
            return undefined;
    }
}

/** Calls ai-api `POST /v1/query/stream` and yields its events as they arrive. */
@Injectable()
export class AiAnswerStream {
    constructor(@Inject(AI_SERVICE_CLIENT) private readonly client: AiServiceClient) {}

    async *answer(
        question: string,
        principal: Principal,
        queryId: string,
        signal: AbortSignal,
    ): AsyncGenerator<AiAnswerEvent> {
        const { response } = await this.client.POST('/v1/query/stream', {
            body: { question, query_id: queryId },
            headers: principalHeaders(principal),
            parseAs: 'stream',
            signal,
        });
        if (!response.ok || !response.body) {
            await response.body?.cancel();
            throw new AiServiceError(response.status);
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        const parser = new SseParser();
        try {
            for (let chunk = await reader.read(); !chunk.done; chunk = await reader.read()) {
                for (const event of parser.push(decoder.decode(chunk.value, { stream: true }))) {
                    const parsed = toAnswerEvent(event);
                    if (parsed) yield parsed;
                }
            }
        } finally {
            reader.releaseLock();
        }
    }
}
