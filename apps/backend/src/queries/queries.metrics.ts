import { type Counter, type Histogram, type Meter, metrics } from '@opentelemetry/api';

/** Seconds: answers run from tens of milliseconds to tens of seconds. */
const LATENCY_BUCKETS = [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 60];

/** How a question ended, as recorded on `docqa_query_duration_seconds`. */
export type QueryOutcome = 'answered' | 'no_answer' | 'failed' | 'cancelled' | 'replayed';

/**
 * Backend query metrics (Prometheus `docqa_query_*`): what users see end to end, next to
 * ai-api's `docqa_answer_*`. Labels stay low-cardinality; no tenant or user ids.
 */
export class QueryMetrics {
    private readonly duration: Histogram;
    private readonly firstToken: Histogram;
    private readonly rejected: Counter;
    private readonly feedback: Counter;

    constructor(meter: Meter = metrics.getMeter('docqa.backend')) {
        this.duration = meter.createHistogram('docqa.query.duration', {
            unit: 's',
            description: 'Request to the end of the answer stream, by outcome.',
            advice: { explicitBucketBoundaries: LATENCY_BUCKETS },
        });
        this.firstToken = meter.createHistogram('docqa.query.time_to_first_token', {
            unit: 's',
            description: 'Request to the first answer text sent to the browser.',
            advice: { explicitBucketBoundaries: LATENCY_BUCKETS },
        });
        this.rejected = meter.createCounter('docqa.query.rejected', {
            unit: '{query}',
            description: 'Questions refused before answering, by reason.',
        });
        this.feedback = meter.createCounter('docqa.feedback', {
            unit: '{rating}',
            description: 'Answer ratings, by rating.',
        });
    }

    finished(outcome: QueryOutcome, seconds: number): void {
        this.duration.record(seconds, { outcome });
    }

    firstText(seconds: number): void {
        this.firstToken.record(seconds);
    }

    refused(reason: 'rate_limited' | 'in_progress'): void {
        this.rejected.add(1, { reason });
    }

    rated(rating: 'up' | 'down'): void {
        this.feedback.add(1, { rating });
    }
}
