import { type DocumentSummary } from '@docqa/contracts';
import { type UploadItem, type UploadPhase } from './data/upload-queue';
import { jobText, needsRefresh, statusView, uploadPercent, uploadText } from './documents.utils';

function doc(status: DocumentSummary['status']): DocumentSummary {
    return { id: '1', title: 'a.pdf', status, sizeBytes: 10, createdAt: '2026-11-30T00:00:00Z' };
}

function item(phase: UploadPhase, sizeBytes = 1000): UploadItem {
    return { id: 'u', name: 'a.pdf', sizeBytes, phase };
}

describe('documents utils', () => {
    it('labels every status and colours failures as errors', () => {
        expect(statusView('ready')).toEqual({ label: 'Ready', color: 'success' });
        expect(statusView('failed').color).toBe('error');
        expect(statusView('rejected').label).toBe('Rejected');
    });

    it('keeps refreshing only while a document is still being processed', () => {
        expect(needsRefresh([doc('ready'), doc('pending')])).toBe(true);
        expect(needsRefresh([doc('ready'), doc('rejected')])).toBe(false);
        expect(needsRefresh([])).toBe(false);
        const finishedJob = { ...doc('pending'), job: { id: 'j', status: 'succeeded' as const } };
        expect(needsRefresh([finishedJob])).toBe(false);
        const runningJob = { ...doc('processing'), job: { id: 'j', status: 'running' as const } };
        expect(needsRefresh([runningJob])).toBe(true);
    });

    it('describes job progress', () => {
        expect(jobText(undefined)).toBe('');
        expect(jobText({ id: 'j', status: 'queued' })).toBe('Queued');
        expect(
            jobText({
                id: 'j',
                status: 'running',
                step: 'extract',
                progressCurrent: 640,
                progressTotal: 2000,
            }),
        ).toBe('extract 640 / 2000');
        expect(jobText({ id: 'j', status: 'running' })).toBe('running');
        expect(jobText({ id: 'j', status: 'failed', errorCode: 'encrypted' })).toBe(
            'Failed (encrypted)',
        );
        expect(jobText({ id: 'j', status: 'succeeded' })).toBe('');
    });

    it('measures hashing and uploading progress only', () => {
        expect(uploadPercent(item({ kind: 'uploading', bytes: 250 }))).toBe(25);
        expect(uploadPercent(item({ kind: 'hashing', bytes: 0 }, 0))).toBe(100);
        expect(uploadPercent(item({ kind: 'completing' }))).toBeNull();
    });

    it('describes each upload phase', () => {
        expect(uploadText(item({ kind: 'hashing', bytes: 500 }))).toBe('Checking file 50%');
        expect(uploadText(item({ kind: 'uploading', bytes: 2048 }, 4096))).toBe(
            'Uploading 2.0 KB of 4.0 KB',
        );
        expect(
            uploadText(
                item({ kind: 'failed', code: 'duplicate_content', message: 'Already there' }),
            ),
        ).toBe('Already there');
        expect(uploadText(item({ kind: 'done', documentId: 'd' }))).toContain('Uploaded');
    });
});
