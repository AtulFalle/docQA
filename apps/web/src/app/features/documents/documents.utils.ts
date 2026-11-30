import { type DocumentSummary, type JobProgress, type VersionStatus } from '@docqa/contracts';
import { type UploadItem } from './data/upload-queue';
import { formatBytes } from './data/upload.utils';

export type StatusColor = 'neutral' | 'success' | 'error' | 'warning' | 'info';

const STATUS: Record<VersionStatus, { label: string; color: StatusColor }> = {
    pending: { label: 'Waiting', color: 'neutral' },
    scanning: { label: 'Scanning', color: 'info' },
    processing: { label: 'Processing', color: 'info' },
    ready: { label: 'Ready', color: 'success' },
    failed: { label: 'Failed', color: 'error' },
    rejected: { label: 'Rejected', color: 'warning' },
};

/** Statuses that change on their own, so the list keeps refreshing while any is shown. */
const MOVING: ReadonlySet<VersionStatus> = new Set(['pending', 'scanning', 'processing']);

export function statusView(status: VersionStatus): { label: string; color: StatusColor } {
    return STATUS[status];
}

/** True while a document is still changing: in progress, and its job (if any) not finished. */
export function needsRefresh(documents: readonly DocumentSummary[]): boolean {
    return documents.some(
        (d) =>
            MOVING.has(d.status) &&
            (!d.job || d.job.status === 'queued' || d.job.status === 'running'),
    );
}

/** One line about the ingest job, for example `extract 640 / 2000`. */
export function jobText(job: JobProgress | undefined): string {
    if (!job) return '';
    if (job.status === 'failed') return `Failed${job.errorCode ? ` (${job.errorCode})` : ''}`;
    if (job.status !== 'running') return job.status === 'queued' ? 'Queued' : '';
    const step = job.step ?? 'running';
    if (job.progressCurrent === undefined || job.progressTotal === undefined) return step;
    return `${step} ${job.progressCurrent} / ${job.progressTotal}`;
}

/** Percent done for the upload's progress bar, or null when there is nothing to measure. */
export function uploadPercent(item: UploadItem): number | null {
    const phase = item.phase;
    if (phase.kind !== 'hashing' && phase.kind !== 'uploading') return null;
    return item.sizeBytes === 0 ? 100 : Math.round((phase.bytes / item.sizeBytes) * 100);
}

/** What the upload is doing, in words. */
export function uploadText(item: UploadItem): string {
    const phase = item.phase;
    switch (phase.kind) {
        case 'waiting':
            return 'Waiting';
        case 'hashing':
            return `Checking file ${uploadPercent(item) ?? 0}%`;
        case 'uploading':
            return `Uploading ${formatBytes(phase.bytes)} of ${formatBytes(item.sizeBytes)}`;
        case 'completing':
            return 'Finishing';
        case 'done':
            return 'Uploaded; processing starts shortly';
        case 'failed':
            return phase.message;
        case 'cancelled':
            return 'Cancelled';
    }
}
