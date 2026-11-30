import { HttpErrorResponse } from '@angular/common/http';
import { TestBed } from '@angular/core/testing';
import { type UploadPlan } from '@docqa/contracts';
import { of, throwError } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';
import { PartUrlExpiredError } from './part-uploader';
import { UPLOAD_TRANSPORT, type UploadTransport, UploadQueue } from './upload-queue';

const parts = vi.fn<UploadTransport['sendParts']>();
const transport: UploadTransport = { hash: async () => 'c'.repeat(64), sendParts: parts };

function plan(overrides: Partial<UploadPlan> = {}): UploadPlan {
    return {
        uploadId: 'up-1',
        status: 'initiated',
        partSizeBytes: 4,
        partCount: 2,
        uploadedParts: [],
        partUrls: [
            { partNumber: 1, url: '/docqa-raw/p1' },
            { partNumber: 2, url: '/docqa-raw/p2' },
        ],
        urlsExpireAt: '2026-11-30T12:15:00Z',
        expiresAt: '2026-12-01T12:00:00Z',
        ...overrides,
    };
}

const done = {
    documentId: 'd-1',
    documentVersionId: 'v-1',
    jobId: 'j-1',
    status: 'pending' as const,
};

function setup() {
    const api = {
        startUpload: vi.fn(() => of(plan())),
        uploadPlan: vi.fn(() =>
            of(plan({ uploadedParts: [1], partUrls: [{ partNumber: 2, url: '/p2' }] })),
        ),
        completeUpload: vi.fn(() => of(done)),
        abortUpload: vi.fn(() => of(undefined)),
    };
    TestBed.configureTestingModule({
        providers: [
            UploadQueue,
            { provide: ApiClient, useValue: api },
            { provide: UPLOAD_TRANSPORT, useValue: transport },
        ],
    });
    return { api, queue: TestBed.inject(UploadQueue) };
}

function file(name = 'report.pdf', type = 'application/pdf'): File {
    return new File(['12345678'], name, { type, lastModified: 1 });
}

async function settle(queue: UploadQueue): Promise<void> {
    await vi.waitFor(() => expect(queue.active()).toBe(false));
}

describe('UploadQueue', () => {
    beforeEach(() => {
        localStorage.clear();
        parts.mockReset();
        parts.mockResolvedValue(undefined);
    });

    it('hashes, starts, sends every part and completes with the chosen visibility', async () => {
        const { api, queue } = setup();

        expect(queue.add([file()], 'tenant')).toEqual([]);
        await settle(queue);

        expect(api.startUpload).toHaveBeenCalledWith({
            filename: 'report.pdf',
            sizeBytes: 8,
            mimeType: 'application/pdf',
            sha256: 'c'.repeat(64),
        });
        expect(parts.mock.calls[0]?.[0].parts).toHaveLength(2);
        expect(api.completeUpload).toHaveBeenCalledWith('up-1', { visibility: 'tenant' });
        expect(queue.items()[0]?.phase).toEqual({ kind: 'done', documentId: 'd-1' });
        expect(queue.completed()).toBe(1);
        expect(localStorage.getItem('docqa.uploads')).toBe('{}');
    });

    it('skips files of a type that is not accepted', () => {
        const { queue } = setup();
        expect(queue.add([file('photo.png', 'image/png')], 'private')).toEqual(['photo.png']);
        expect(queue.items()).toEqual([]);
    });

    it('resumes the remembered upload of the same file instead of starting again', async () => {
        const { api, queue } = setup();
        localStorage.setItem('docqa.uploads', JSON.stringify({ 'report.pdf|8|1': 'up-1' }));

        queue.add([file()], 'private');
        await settle(queue);

        expect(api.startUpload).not.toHaveBeenCalled();
        expect(api.uploadPlan).toHaveBeenCalledWith('up-1');
        expect(parts.mock.calls[0]?.[0].parts).toEqual([{ partNumber: 2, url: '/p2' }]);
    });

    it('starts a new upload when the remembered one has expired', async () => {
        const { api, queue } = setup();
        localStorage.setItem('docqa.uploads', JSON.stringify({ 'report.pdf|8|1': 'old' }));
        api.uploadPlan.mockReturnValueOnce(
            throwError(() => new HttpErrorResponse({ status: 410 })),
        );

        queue.add([file()], 'private');
        await settle(queue);

        expect(api.startUpload).toHaveBeenCalled();
        expect(queue.items()[0]?.phase.kind).toBe('done');
    });

    it('fetches fresh part URLs when they expire mid-upload', async () => {
        const { api, queue } = setup();
        parts.mockRejectedValueOnce(new PartUrlExpiredError());

        queue.add([file()], 'private');
        await settle(queue);

        expect(api.uploadPlan).toHaveBeenCalledWith('up-1');
        expect(parts).toHaveBeenCalledTimes(2);
        expect(queue.items()[0]?.phase.kind).toBe('done');
    });

    it('shows the API message when an upload is refused, and retries on request', async () => {
        const { api, queue } = setup();
        api.startUpload.mockReturnValueOnce(
            throwError(
                () =>
                    new HttpErrorResponse({
                        status: 409,
                        error: {
                            statusCode: 409,
                            error: 'duplicate_content',
                            message: 'Already uploaded',
                        },
                    }),
            ),
        );

        queue.add([file()], 'private');
        await settle(queue);
        const id = queue.items()[0]?.id ?? '';
        expect(queue.items()[0]?.phase).toEqual({
            kind: 'failed',
            code: 'duplicate_content',
            message: 'Already uploaded',
        });

        queue.retry(id);
        await settle(queue);
        expect(queue.items()[0]?.phase.kind).toBe('done');
    });

    it('cancels an upload in progress and tells the backend', async () => {
        const { api, queue } = setup();
        let release: () => void = () => undefined;
        parts.mockImplementationOnce(() => new Promise<void>((resolve) => (release = resolve)));

        queue.add([file()], 'private');
        await vi.waitFor(() => expect(parts).toHaveBeenCalled());
        const id = queue.items()[0]?.id ?? '';
        queue.cancel(id);
        release();
        await settle(queue);

        expect(queue.items()[0]?.phase.kind).toBe('cancelled');
        expect(api.abortUpload).toHaveBeenCalledWith('up-1');
        expect(api.completeUpload).not.toHaveBeenCalled();

        queue.clearFinished();
        expect(queue.items()).toEqual([]);
    });
});
