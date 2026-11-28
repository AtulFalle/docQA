import { type ApiErrorResponse } from '../common/api-error.models';
import { type Id } from '../common/primitives.models';

/** Outcome of a question (queries.status). Mirrors QueryStatus in docqa_core and the CHECK. */
export const QUERY_STATUSES = ['pending', 'answered', 'no_answer', 'failed'] as const;
export type QueryStatus = (typeof QUERY_STATUSES)[number];

/** Body of `QUERY /api/v1/queries`. The reply is a server-sent event stream. */
export interface AskQuestionRequest {
    /** 1 to 2000 characters. */
    question: string;
}

/** Server-sent events of the query stream, in order: query, delta*, then done or error. */
export const QUERY_STREAM_EVENTS = ['query', 'delta', 'done', 'error'] as const;
export type QueryStreamEvent = (typeof QUERY_STREAM_EVENTS)[number];

/** `query` event: sent first, once the question is stored. */
export interface QueryStartedEvent {
    queryId: Id;
    requestId: string;
    /** True when an earlier request with the same Idempotency-Key is being replayed. */
    replayed: boolean;
}

/** `delta` event: raw model text as it is written. Citation markers are not checked yet. */
export interface AnswerDeltaEvent {
    text: string;
}

/** One source an answer cites. `ordinal` matches the `[n]` marker in the answer text. */
export interface AnswerCitation {
    ordinal: number;
    documentId: Id;
    documentTitle: string;
    documentVersionId: Id;
    chunkId: Id;
    pageStart?: number;
    pageEnd?: number;
    /** Up to 280 characters of the cited passage. */
    quote: string;
    score?: number;
}

/** `done` event: the checked answer. Clients replace the streamed text with `answer`. */
export interface QueryAnswer {
    queryId: Id;
    answerId: Id;
    answer: string;
    /** True when the documents the user may read do not answer the question. */
    abstained: boolean;
    citations: AnswerCitation[];
    model: string;
    promptVersion: string;
}

/** `error` event: the stream failed after it started. Same envelope as HTTP errors. */
export type QueryErrorEvent = ApiErrorResponse;

/** A user's rating of an answer (feedback.rating). Mirrors FeedbackRating in docqa_core. */
export const FEEDBACK_RATINGS = ['up', 'down'] as const;
export type FeedbackRating = (typeof FEEDBACK_RATINGS)[number];

/** Body of `PUT /api/v1/answers/{answerId}/feedback`. Sending it again replaces the rating. */
export interface SubmitFeedbackRequest {
    rating: FeedbackRating;
    /** Optional, up to 2000 characters. */
    comment?: string;
}

/** The stored rating. */
export interface FeedbackResponse {
    answerId: Id;
    rating: FeedbackRating;
    comment?: string;
}
