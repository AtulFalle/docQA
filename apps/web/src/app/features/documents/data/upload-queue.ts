import { HttpErrorResponse } from '@angular/common/http';
import { InjectionToken, Injectable, computed, inject, signal } from '@angular/core';
import { type UploadMimeType, type UploadPlan, type UploadVisibility } from '@docqa/contracts';
import { firstValueFrom } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';
import { PartUrlExpiredError, uploadParts } from './part-uploader';
import { sha256OfFile } from './sha256';
import { describeError, fileFingerprint, uploadMimeType } from './upload.utils';

/** Files uploaded at once; the backend allows 5 per user. */
const FILE_CONCURRENCY = 3;
/** Times a resumed upload fetches fresh part URLs before giving up. */
const MAX_PLAN_REFRESHES = 5;
const RESUME_KEY = 'docqa.uploads';

/** Hashing and part sending, injectable so tests can replace the file and network work. */
export interface UploadTransport {
    hash: typeof sha256OfFile;
    sendParts: typeof uploadParts;
}

export const UPLOAD_TRANSPORT = new InjectionToken<UploadTransport>('UploadTransport', {
    factory: (): UploadTransport => ({ hash: sha256OfFile, sendParts: uploadParts }),
});

export type UploadPhase =
    | { kind: 'waiting' }
    | { kind: 'hashing'; bytes: number }
    | { kind: 'uploading'; bytes: number }
    | { kind: 'completing' }
    | { kind: 'done'; documentId: string }
    | { kind: 'failed'; code: string; message: string }
    | { kind: 'cancelled' };

export interface UploadItem {
    id: string;
    name: string;
    sizeBytes: number;
    phase: UploadPhase;
}

interface Entry {
    file: File;
    mimeType: UploadMimeType;
    visibility: UploadVisibility;
    abort: AbortController;
    uploadId?: string;
}

/**
 * Runs file uploads in the browser: hash, start (or resume), send parts, complete. State is a
 * signal list the page renders. An interrupted upload resumes when the same file is picked
 * again, because its upload id is remembered per file fingerprint.
 */
@Injectable()
export class UploadQueue {
    private readonly api = inject(ApiClient);
    private readonly transport = inject(UPLOAD_TRANSPORT);
    private readonly entries = new Map<string, Entry>();
    private readonly state = signal<UploadItem[]>([]);
    private running = 0;

    readonly items = this.state.asReadonly();
    /** Increments when an upload completes, so the document list can refresh. */
    readonly completed = signal(0);
    readonly active = computed((): boolean =>
        this.state().some((i) => !['done', 'failed', 'cancelled'].includes(i.phase.kind)),
    );

    /** Queues files. Returns the names of files skipped because their type is not accepted. */
    add(files: readonly File[], visibility: UploadVisibility): string[] {
        const skipped: string[] = [];
        for (const file of files) {
            const mimeType = uploadMimeType(file);
            if (!mimeType) {
                skipped.push(file.name);
                continue;
            }
            const id = crypto.randomUUID();
            this.entries.set(id, { file, mimeType, visibility, abort: new AbortController() });
            this.state.update((items) => [
                ...items,
                { id, name: file.name, sizeBytes: file.size, phase: { kind: 'waiting' } },
            ]);
        }
        this.pump();
        return skipped;
    }

    retry(id: string): void {
        const entry = this.entries.get(id);
        if (!entry) return;
        entry.abort = new AbortController();
        this.setPhase(id, { kind: 'waiting' });
        this.pump();
    }

    cancel(id: string): void {
        const entry = this.entries.get(id);
        if (!entry) return;
        entry.abort.abort();
        this.setPhase(id, { kind: 'cancelled' });
        forgetUpload(entry.file);
        if (entry.uploadId)
            void firstValueFrom(this.api.abortUpload(entry.uploadId)).catch(() => null);
    }

    clearFinished(): void {
        const finished = new Set(['done', 'cancelled']);
        for (const item of this.state()) {
            if (finished.has(item.phase.kind)) this.entries.delete(item.id);
        }
        this.state.update((items) => items.filter((i) => !finished.has(i.phase.kind)));
    }

    private pump(): void {
        while (this.running < FILE_CONCURRENCY) {
            const next = this.state().find((i) => i.phase.kind === 'waiting');
            if (!next) return;
            this.running++;
            this.setPhase(next.id, { kind: 'hashing', bytes: 0 });
            void this.run(next.id).finally(() => {
                this.running--;
                this.pump();
            });
        }
    }

    private async run(id: string): Promise<void> {
        const entry = this.entries.get(id);
        if (!entry) return;
        const { file, abort } = entry;
        try {
            const sha256 = await this.transport.hash(
                file,
                (bytes) => this.setPhase(id, { kind: 'hashing', bytes }),
                abort.signal,
            );
            let plan = await this.planFor(entry, sha256);
            entry.uploadId = plan.uploadId;
            rememberUpload(file, plan.uploadId);
            plan = await this.sendParts(id, entry, plan);
            abort.signal.throwIfAborted();
            this.setPhase(id, { kind: 'completing' });
            const done = await firstValueFrom(
                this.api.completeUpload(plan.uploadId, { visibility: entry.visibility }),
            );
            forgetUpload(file);
            this.setPhase(id, { kind: 'done', documentId: done.documentId });
            this.completed.update((n) => n + 1);
        } catch (err) {
            if (abort.signal.aborted) return;
            const { code, message } = describeError(err);
            if (code === 'duplicate_content' || code.startsWith('upload_')) forgetUpload(file);
            this.setPhase(id, { kind: 'failed', code, message });
        }
    }

    /** Resume the remembered upload of this file, or start a new one. */
    private async planFor(entry: Entry, sha256: string): Promise<UploadPlan> {
        const remembered = recalledUpload(entry.file);
        if (remembered) {
            try {
                return await firstValueFrom(this.api.uploadPlan(remembered));
            } catch (err) {
                const gone = err instanceof HttpErrorResponse && [404, 410].includes(err.status);
                if (!gone) throw err;
                forgetUpload(entry.file);
            }
        }
        return firstValueFrom(
            this.api.startUpload({
                filename: entry.file.name,
                sizeBytes: entry.file.size,
                mimeType: entry.mimeType,
                sha256,
            }),
        );
    }

    /** Sends the missing parts, fetching fresh URLs when they expire. */
    private async sendParts(id: string, entry: Entry, first: UploadPlan): Promise<UploadPlan> {
        let plan = first;
        let bytes = plan.uploadedParts.length * plan.partSizeBytes;
        this.setPhase(id, { kind: 'uploading', bytes: Math.min(bytes, entry.file.size) });
        for (let refresh = 0; ; refresh++) {
            try {
                await this.transport.sendParts({
                    file: entry.file,
                    partSizeBytes: plan.partSizeBytes,
                    parts: plan.partUrls,
                    signal: entry.abort.signal,
                    onPartDone: (size) => {
                        bytes += size;
                        this.setPhase(id, {
                            kind: 'uploading',
                            bytes: Math.min(bytes, entry.file.size),
                        });
                    },
                });
                return plan;
            } catch (err) {
                if (!(err instanceof PartUrlExpiredError) || refresh >= MAX_PLAN_REFRESHES)
                    throw err;
                plan = await firstValueFrom(this.api.uploadPlan(plan.uploadId));
                bytes = plan.uploadedParts.length * plan.partSizeBytes;
            }
        }
    }

    private setPhase(id: string, phase: UploadPhase): void {
        this.state.update((items) => items.map((i) => (i.id === id ? { ...i, phase } : i)));
    }
}

function readResumeMap(): Record<string, string> {
    try {
        const raw = localStorage.getItem(RESUME_KEY);
        const parsed: unknown = raw ? JSON.parse(raw) : {};
        if (typeof parsed !== 'object' || parsed === null) return {};
        const entries: [string, unknown][] = Object.entries(parsed);
        return Object.fromEntries(
            entries.filter((entry): entry is [string, string] => typeof entry[1] === 'string'),
        );
    } catch {
        return {};
    }
}

function writeResumeMap(map: Record<string, string>): void {
    try {
        localStorage.setItem(RESUME_KEY, JSON.stringify(map));
    } catch {
        // Storage blocked (private mode): uploads still work, they just cannot resume.
    }
}

function recalledUpload(file: File): string | undefined {
    return readResumeMap()[fileFingerprint(file)];
}

function rememberUpload(file: File, uploadId: string): void {
    writeResumeMap({ ...readResumeMap(), [fileFingerprint(file)]: uploadId });
}

function forgetUpload(file: File): void {
    const { [fileFingerprint(file)]: _gone, ...rest } = readResumeMap();
    writeResumeMap(rest);
}
