import { HttpErrorResponse } from '@angular/common/http';
import { type ApiErrorResponse, UPLOAD_MIME_TYPES, type UploadMimeType } from '@docqa/contracts';

/** Extensions mapped to an accepted MIME type, for browsers that leave `File.type` empty. */
const BY_EXTENSION: Record<string, UploadMimeType> = {
    pdf: 'application/pdf',
    txt: 'text/plain',
    md: 'text/markdown',
    markdown: 'text/markdown',
};

/** What the file picker accepts. */
export const ACCEPT = '.pdf,.txt,.md,.markdown';

function isUploadMime(type: string): type is UploadMimeType {
    return (UPLOAD_MIME_TYPES as readonly string[]).includes(type);
}

/** The accepted MIME type of a file, by its type or else its extension; null if not accepted. */
export function uploadMimeType(file: Pick<File, 'name' | 'type'>): UploadMimeType | null {
    if (isUploadMime(file.type)) return file.type;
    const extension = file.name.split('.').pop()?.toLowerCase() ?? '';
    return BY_EXTENSION[extension] ?? null;
}

/** Identifies the same file picked again, so an interrupted upload can resume. */
export function fileFingerprint(file: Pick<File, 'name' | 'size' | 'lastModified'>): string {
    return `${file.name}|${file.size}|${file.lastModified}`;
}

function isApiError(body: unknown): body is ApiErrorResponse {
    return typeof body === 'object' && body !== null && 'error' in body && 'message' in body;
}

/** The `error` code and message of a failed API call, with a fallback for network errors. */
export function describeError(err: unknown): { code: string; message: string } {
    if (err instanceof HttpErrorResponse && isApiError(err.error)) {
        return { code: err.error.error, message: err.error.message };
    }
    if (err instanceof HttpErrorResponse && err.status === 0) {
        return { code: 'network', message: 'The server could not be reached' };
    }
    if (err instanceof Error) return { code: 'error', message: err.message };
    return { code: 'error', message: 'Something went wrong' };
}

/** Human-readable size, for example `12.4 MB`. */
export function formatBytes(bytes: number): string {
    const units = ['B', 'KB', 'MB', 'GB'];
    let value = bytes;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
        value /= 1024;
        unit++;
    }
    return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}
