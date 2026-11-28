import { contractRef } from '../openapi/contract-ref';

export const QUERIES_PATH = '/api/v1/queries';

const errorResponse = (description: string): object => ({
    description,
    content: { 'application/json': { schema: contractRef('ApiErrorResponse') } },
});

/**
 * The `QUERY /api/v1/queries` operation. @nestjs/swagger documents only the classic methods, so
 * this is added to the document by hand, under the `query` key of OpenAPI 3.2 path items.
 */
export const QUERY_OPERATION = {
    tags: ['queries'],
    operationId: 'QueriesController_ask',
    summary: 'Ask a question; the answer streams back as server-sent events',
    description:
        'HTTP QUERY (RFC 10008). Events, in order: `query` (QueryStartedEvent) once the question ' +
        'is stored, `delta` (AnswerDeltaEvent) with raw model text as it is written, then `done` ' +
        '(QueryAnswer) or `error` (ApiErrorResponse). A `: ping` comment is sent every 15 s.',
    parameters: [
        {
            name: 'Idempotency-Key',
            in: 'header',
            required: false,
            description: 'A retry with the same key replays the first answer.',
            schema: { type: 'string', pattern: '^[A-Za-z0-9_-]{8,128}$' },
        },
        {
            name: 'X-Docqa-Dev-User',
            in: 'header',
            required: false,
            description: 'Seeded user to act as (AUTH_MODE=dev, local only).',
            schema: { type: 'string' },
        },
    ],
    requestBody: {
        required: true,
        content: { 'application/json': { schema: contractRef('AskQuestionRequest') } },
    },
    responses: {
        '200': {
            description: 'The answer stream.',
            content: {
                'text/event-stream': {
                    schema: {
                        oneOf: [
                            contractRef('QueryStartedEvent'),
                            contractRef('AnswerDeltaEvent'),
                            contractRef('QueryAnswer'),
                            contractRef('ApiErrorResponse'),
                        ],
                    },
                },
            },
        },
        '400': errorResponse('Invalid question or Idempotency-Key'),
        '401': errorResponse('Not signed in'),
        '409': errorResponse('The same Idempotency-Key is still being answered'),
        '429': errorResponse('Too many questions; see Retry-After'),
    },
};
