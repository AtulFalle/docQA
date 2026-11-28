import { z } from 'zod';
import {
    type AskQuestionRequest,
    FEEDBACK_RATINGS,
    type SubmitFeedbackRequest,
} from '@docqa/contracts';

export const MAX_QUESTION_LENGTH = 2000;
export const MAX_COMMENT_LENGTH = 2000;
/** Idempotency-Key header: an opaque client token, e.g. a UUID. */
export const IDEMPOTENCY_KEY = z.string().regex(/^[A-Za-z0-9_-]{8,128}$/);

/** A UUID path parameter (any version; ids are UUIDv7). */
export const idSchema = z.uuid();

export const askQuestionSchema: z.ZodType<AskQuestionRequest> = z.strictObject({
    question: z
        .string()
        .trim()
        .min(1, 'Enter a question')
        .max(MAX_QUESTION_LENGTH, `Keep the question under ${MAX_QUESTION_LENGTH} characters`),
});

export const submitFeedbackSchema: z.ZodType<SubmitFeedbackRequest> = z.strictObject({
    rating: z.enum(FEEDBACK_RATINGS),
    comment: z.string().trim().max(MAX_COMMENT_LENGTH).optional(),
});
