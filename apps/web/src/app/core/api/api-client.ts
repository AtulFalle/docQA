import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import {
    type AccessPrincipals,
    type AskQuestionRequest,
    type CompleteUploadRequest,
    type CompleteUploadResponse,
    type CreateGroupRequest,
    type DevUser,
    type DocumentAccess,
    type DocumentPage,
    type FeedbackResponse,
    type GrantDocumentAccessRequest,
    type InfoResponse,
    type JobProgress,
    type LivenessResponse,
    type ReadinessResponse,
    type StartUploadRequest,
    type SubmitFeedbackRequest,
    type TenantGroup,
    type TenantGroupList,
    type TenantUser,
    type TenantUserList,
    type UpdateTenantUserRequest,
    type UploadPlan,
} from '@docqa/contracts';
import { type Observable, catchError, of, throwError } from 'rxjs';
import { Auth } from '../auth/auth';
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
    private readonly auth = inject(Auth);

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
        const token = this.auth.accessToken();
        const user = this.session.user();
        if (token) headers['Authorization'] = `Bearer ${token}`;
        else if (user) headers[DEV_USER_HEADER] = user;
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

    /** Starts a presigned multipart upload; limits and duplicates are checked here. */
    startUpload(body: StartUploadRequest): Observable<UploadPlan> {
        return this.http.post<UploadPlan>(`${BASE}/uploads`, body);
    }

    /** Parts already stored and fresh URLs for the rest, to resume an upload. */
    uploadPlan(uploadId: string): Observable<UploadPlan> {
        return this.http.get<UploadPlan>(`${BASE}/uploads/${uploadId}`);
    }

    completeUpload(
        uploadId: string,
        body: CompleteUploadRequest,
    ): Observable<CompleteUploadResponse> {
        return this.http.post<CompleteUploadResponse>(`${BASE}/uploads/${uploadId}/complete`, body);
    }

    abortUpload(uploadId: string): Observable<void> {
        return this.http.delete<void>(`${BASE}/uploads/${uploadId}`);
    }

    /** Documents the user can read, newest first. */
    documents(cursor?: string): Observable<DocumentPage> {
        const params: Record<string, string> = cursor ? { cursor } : {};
        return this.http.get<DocumentPage>(`${BASE}/documents`, { params });
    }

    job(jobId: string): Observable<JobProgress> {
        return this.http.get<JobProgress>(`${BASE}/jobs/${jobId}`);
    }

    // --- Tenant administration (tenant admins only; the backend answers 403 otherwise) ---

    adminUsers(): Observable<TenantUserList> {
        return this.http.get<TenantUserList>(`${BASE}/admin/users`);
    }

    updateAdminUser(userId: string, body: UpdateTenantUserRequest): Observable<TenantUser> {
        return this.http.patch<TenantUser>(`${BASE}/admin/users/${userId}`, body);
    }

    adminGroups(): Observable<TenantGroupList> {
        return this.http.get<TenantGroupList>(`${BASE}/admin/groups`);
    }

    createGroup(body: CreateGroupRequest): Observable<TenantGroup> {
        return this.http.post<TenantGroup>(`${BASE}/admin/groups`, body);
    }

    deleteGroup(groupId: string): Observable<void> {
        return this.http.delete<void>(`${BASE}/admin/groups/${groupId}`);
    }

    setGroupMember(groupId: string, userId: string, member: boolean): Observable<void> {
        const url = `${BASE}/admin/groups/${groupId}/members/${userId}`;
        return member ? this.http.put<void>(url, null) : this.http.delete<void>(url);
    }

    /** Deletes a document: hidden at once, purged after the grace period (managers only). */
    deleteDocument(documentId: string): Observable<void> {
        return this.http.delete<void>(`${BASE}/documents/${documentId}`);
    }

    // --- Document access (the document's managers only; 403/404 otherwise) ---

    documentAccess(documentId: string): Observable<DocumentAccess> {
        return this.http.get<DocumentAccess>(`${BASE}/documents/${documentId}/access`);
    }

    grantDocumentAccess(
        documentId: string,
        body: GrantDocumentAccessRequest,
    ): Observable<DocumentAccess> {
        return this.http.put<DocumentAccess>(`${BASE}/documents/${documentId}/access`, body);
    }

    revokeDocumentAccess(documentId: string, entryId: string): Observable<void> {
        return this.http.delete<void>(`${BASE}/documents/${documentId}/access/${entryId}`);
    }

    accessPrincipals(): Observable<AccessPrincipals> {
        return this.http.get<AccessPrincipals>(`${BASE}/access/principals`);
    }
}
