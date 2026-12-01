import { Pipe, type PipeTransform } from '@angular/core';
import { type DocumentSummary } from '@docqa/contracts';
import { formatBytes } from '../data/upload.utils';
import { type StatusColor, jobText, statusView } from '../documents.utils';

/** What one table row shows, worked out once per refresh. */
export interface DocumentRow {
    id: string;
    title: string;
    statusLabel: string;
    statusColor: StatusColor;
    /** Job step or rejection reason, empty when there is nothing to add. */
    detail: string;
    size: string;
    createdAt: string;
    /** Whether you may change who can access it. */
    canManage: boolean;
}

export function toDocumentRow(doc: DocumentSummary): DocumentRow {
    const status = statusView(doc.status);
    const rejection = doc.rejectionReason ? doc.rejectionReason.replaceAll('_', ' ') : '';
    return {
        id: doc.id,
        title: doc.title,
        statusLabel: status.label,
        statusColor: status.color,
        detail: rejection || jobText(doc.job),
        size: formatBytes(doc.sizeBytes),
        createdAt: doc.createdAt,
        canManage: doc.canManageAccess === true,
    };
}

function isDocumentRow(value: object): value is DocumentRow {
    return 'statusLabel' in value && 'title' in value;
}

/** Narrows the table's untyped row (`object`) back to a `DocumentRow` in the template. */
@Pipe({ name: 'documentRow' })
export class DocumentRowPipe implements PipeTransform {
    transform(value: object): DocumentRow | null {
        return isDocumentRow(value) ? value : null;
    }
}
