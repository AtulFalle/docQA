import { type Counter, type Meter, metrics } from '@opentelemetry/api';

/** Why an upload ended or was refused, as the `outcome` label. */
export type UploadOutcome =
    'completed' | 'aborted' | 'duplicate' | 'refused' | 'incomplete' | 'size_mismatch';

/**
 * Upload metrics (Prometheus `docqa_upload_*`). Labels stay low-cardinality: no tenant, user
 * or file names.
 */
export class UploadMetrics {
    private readonly started: Counter;
    private readonly ended: Counter;
    private readonly bytes: Counter;

    constructor(meter: Meter = metrics.getMeter('docqa.backend')) {
        this.started = meter.createCounter('docqa.upload.started', {
            unit: '{upload}',
            description: 'Uploads started, by MIME type.',
        });
        this.ended = meter.createCounter('docqa.upload.ended', {
            unit: '{upload}',
            description: 'Uploads finished or refused, by outcome.',
        });
        this.bytes = meter.createCounter('docqa.upload.bytes', {
            unit: 'By',
            description: 'Bytes of completed uploads.',
        });
    }

    start(mimeType: string): void {
        this.started.add(1, { mime_type: mimeType });
    }

    end(outcome: UploadOutcome, bytes = 0): void {
        this.ended.add(1, { outcome });
        if (outcome === 'completed') this.bytes.add(bytes);
    }
}
