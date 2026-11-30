import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { ElAlert } from '@docqa/ui/alert/alert';
import { ElButton } from '@docqa/ui/button/button';
import { ElFileUpload } from '@docqa/ui/file-upload/file-upload';
import { ElList, ElListItem } from '@docqa/ui/list/list';
import { ElProgress } from '@docqa/ui/progress/progress';
import { ElSlideToggle } from '@docqa/ui/slide-toggle/slide-toggle';
import { ElStack } from '@docqa/ui/stack/stack';
import { UploadQueue } from '../data/upload-queue';
import { ACCEPT } from '../data/upload.utils';
import { uploadPercent, uploadText } from '../documents.utils';

/** One upload as the list shows it. */
interface UploadRow {
    id: string;
    name: string;
    text: string;
    percent: number | null;
    failed: boolean;
    canCancel: boolean;
    canRetry: boolean;
}

/** Pick files, choose who can read them, and watch each upload's progress. */
@Component({
    selector: 'dq-upload-panel',
    changeDetection: ChangeDetectionStrategy.OnPush,
    imports: [
        ElAlert,
        ElButton,
        ElFileUpload,
        ElList,
        ElListItem,
        ElProgress,
        ElSlideToggle,
        ElStack,
    ],
    templateUrl: './upload-panel.html',
    styleUrl: './upload-panel.scss',
})
export class UploadPanel {
    private readonly queue = inject(UploadQueue);
    protected readonly accept = ACCEPT;
    protected readonly picked = signal<File[]>([]);
    protected readonly shareWithTenant = signal(false);
    protected readonly skipped = signal<string[]>([]);
    protected readonly rows = computed((): UploadRow[] =>
        this.queue.items().map((item) => {
            const kind = item.phase.kind;
            return {
                id: item.id,
                name: item.name,
                text: uploadText(item),
                percent: uploadPercent(item),
                failed: kind === 'failed',
                canCancel: !['done', 'failed', 'cancelled'].includes(kind),
                canRetry: kind === 'failed',
            };
        }),
    );
    protected readonly hasFinished = computed((): boolean =>
        this.queue.items().some((i) => i.phase.kind === 'done' || i.phase.kind === 'cancelled'),
    );

    protected upload(): void {
        const files = this.picked();
        if (files.length === 0) return;
        this.skipped.set(this.queue.add(files, this.shareWithTenant() ? 'tenant' : 'private'));
        this.picked.set([]);
    }

    protected cancel(id: string): void {
        this.queue.cancel(id);
    }

    protected retry(id: string): void {
        this.queue.retry(id);
    }

    protected clearFinished(): void {
        this.queue.clearFinished();
    }
}
