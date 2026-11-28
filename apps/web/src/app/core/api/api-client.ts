import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import {
    type AskQuestionRequest,
    type DevUser,
    type FeedbackResponse,
    type InfoResponse,
    type LivenessResponse,
    type ReadinessResponse,
    type SubmitFeedbackRequest,
} from '@docqa/contracts';
import { type Observable, catchError, of, throwError } from 'rxjs';
import { DevSession } from '../auth/dev-session';
import { DEV_USER_HEADER } from '../http/dev-user.interceptor';
import { type QueryStreamUpdate, queryStream } from './query-stream';

const BASE = '/api/v1';

function isReadinessBody(body: unknown): body is ReadinessResponse {
    return typeof body === 'object' && body !== null && 'status' in body;
}

@Injectable({ providedIn: 'root' })
export class ApiClient {
    private readonly http = inject(HttpClient);
    private readonly session = inject(DevSession);

    liveness(): Observable<LivenessResponse> {
        return this.http.get<LivenessResponse>(`${BASE}/health`);
    }

    /** The backend answers 503 with a ReadinessResponse body when a dependency is down; that is data, not an error. */
    readiness(): Observable<ReadinessResponse> {
        return this.http
            .get<ReadinessResponse>(`${BASE}/health/ready`)
            .pipe(
                catchError((err: unknown) =>
                    err instanceof HttpErrorResponse &&
                    err.status === 503 &&
                    isReadinessBody(err.error)
                        ? of(err.error)
                        : throwError(() => err),
                ),
            );
    }

    info(): Observable<InfoResponse> {
        return this.http.get<InfoResponse>(`${BASE}/info`);
    }

    /** Seeded users to act as; empty when the backend does not run with AUTH_MODE=dev. */
    devUsers(): Observable<DevUser[]> {
        return this.http
            .get<DevUser[]>(`${BASE}/dev/users`)
            .pipe(
                catchError((err: unknown) =>
                    err instanceof HttpErrorResponse && err.status === 404
                        ? of([])
                        : throwError(() => err),
                ),
            );
    }

    /**
     * `QUERY /api/v1/queries`: the answer streams back as server-sent events. Uses fetch, since
     * HttpClient cannot read a response while it arrives. The same `idempotencyKey` on a retry
     * replays the first answer instead of asking again.
     */
    ask(question: string, idempotencyKey: string): Observable<QueryStreamUpdate> {
        const body: AskQuestionRequest = { question };
        const headers: Record<string, string> = {
            'Content-Type': 'application/json',
            Accept: 'text/event-stream',
            'X-Request-ID': crypto.randomUUID(),
            'Idempotency-Key': idempotencyKey,
        };
        const user = this.session.user();
        if (user) headers[DEV_USER_HEADER] = user;
        return queryStream(`${BASE}/queries`, {
            method: 'QUERY',
            headers,
            body: JSON.stringify(body),
        });
    }

    /** Rates an answer; rating again replaces the earlier rating. */
    rate(answerId: string, body: SubmitFeedbackRequest): Observable<FeedbackResponse> {
        return this.http.put<FeedbackResponse>(`${BASE}/answers/${answerId}/feedback`, body);
    }
}
