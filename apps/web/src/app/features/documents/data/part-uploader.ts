import { type UploadPartUrl } from '@docqa/contracts';

/** Parts sent at once (ADR 0006: 3–4 parallel PUTs). */
export const PART_CONCURRENCY = 4;
const ATTEMPTS = 3;
const RETRY_BASE_MS = 500;

/** A part URL expired or was refused; the caller fetches a fresh plan and resumes. */
export class PartUrlExpiredError extends Error {
    constructor() {
        super('Upload URLs expired');
        this.name = 'PartUrlExpiredError';
    }
}

export interface PartUploadOptions {
    file: Blob;
    partSizeBytes: number;
    parts: UploadPartUrl[];
    /** Called with the size of each part once storage has it. */
    onPartDone: (bytes: number) => void;
    signal: AbortSignal;
    /** Replaceable in tests. */
    fetchFn?: typeof fetch;
}

/**
 * PUTs each part's bytes to its presigned URL, a few at a time, retrying network and 5xx
 * failures with backoff. Bytes go to storage through the same origin (`/docqa-raw/...`), so no
 * API server or cross-origin request is involved.
 */
export async function uploadParts(options: PartUploadOptions): Promise<void> {
    const queue = [...options.parts];
    const workers = Array.from({ length: Math.min(PART_CONCURRENCY, queue.length) }, async () => {
        for (let part = queue.shift(); part; part = queue.shift()) {
            await uploadPart(options, part);
        }
    });
    await Promise.all(workers);
}

async function uploadPart(options: PartUploadOptions, part: UploadPartUrl): Promise<void> {
    const start = (part.partNumber - 1) * options.partSizeBytes;
    const body = options.file.slice(
        start,
        Math.min(start + options.partSizeBytes, options.file.size),
    );
    for (let attempt = 1; ; attempt++) {
        options.signal.throwIfAborted();
        if (await sendOnce(options, part, body, attempt === ATTEMPTS)) {
            options.onPartDone(body.size);
            return;
        }
        if (attempt >= ATTEMPTS)
            throw new Error(`Part ${part.partNumber} failed ${ATTEMPTS} times`);
        await delay(RETRY_BASE_MS * 2 ** attempt, options.signal);
    }
}

/**
 * One PUT of one part. True when stored, false when worth retrying (network error, 5xx, 429).
 * Throws for an expired URL, a refusal, or a network error on the last attempt.
 */
async function sendOnce(
    options: PartUploadOptions,
    part: UploadPartUrl,
    body: Blob,
    lastAttempt: boolean,
): Promise<boolean> {
    const fetchFn = options.fetchFn ?? fetch;
    let response: Response;
    try {
        response = await fetchFn(part.url, { method: 'PUT', body, signal: options.signal });
    } catch (err) {
        if (options.signal.aborted || lastAttempt) throw err;
        return false;
    }
    if (response.ok) return true;
    if (response.status === 403) throw new PartUrlExpiredError();
    if (response.status < 500 && response.status !== 429) {
        throw new Error(`Storage refused part ${part.partNumber} (${response.status})`);
    }
    return false;
}

function delay(ms: number, signal: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
        const timer = setTimeout(resolve, ms);
        signal.addEventListener(
            'abort',
            () => {
                clearTimeout(timer);
                reject(signal.reason);
            },
            { once: true },
        );
    });
}
