import { type QueryAnswer } from '@docqa/contracts';
import { QueryRequestError } from '../../core/api/query-stream';

/** What the Ask page shows below the form. */
export type AnswerState =
    | { kind: 'idle' }
    | { kind: 'streaming'; text: string }
    | { kind: 'answered'; answer: QueryAnswer }
    | { kind: 'error'; message: string; requestId?: string };

const MESSAGES: Partial<Record<number, string>> = {
    401: 'Choose who to ask as. If the list is empty, run `make seed`.',
    409: 'This question is still being answered.',
    429: 'Too many questions. Wait a moment and try again.',
};

/** Turns a failed request into the message the page shows, with the support reference. */
export function failureState(err: unknown): AnswerState {
    if (err instanceof QueryRequestError) {
        const message =
            MESSAGES[err.status] ?? err.body?.message ?? 'The question could not be sent.';
        return { kind: 'error', message, requestId: err.requestId };
    }
    return { kind: 'error', message: 'Unable to reach the backend. Check your connection.' };
}
