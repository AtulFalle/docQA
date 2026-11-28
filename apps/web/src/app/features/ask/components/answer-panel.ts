import {
    ChangeDetectionStrategy,
    Component,
    computed,
    inject,
    input,
    linkedSignal,
} from '@angular/core';
import { type FeedbackRating, type QueryAnswer } from '@docqa/contracts';
import { ElCard } from '@docqa/ui/card/card';
import { ElChip } from '@docqa/ui/chip/chip';
import { ElList } from '@docqa/ui/list/list';
import { ElListItem } from '@docqa/ui/list/list-item';
import { ElStack } from '@docqa/ui/stack/stack';
import { ApiClient } from '../../../core/api/api-client';

type FeedbackState =
    | { kind: 'none' }
    | { kind: 'saving'; rating: FeedbackRating }
    | { kind: 'saved'; rating: FeedbackRating }
    | { kind: 'error' };

interface CitationRow {
    key: string;
    marker: string;
    title: string;
    pages: string;
    quote: string;
}

/** The streamed text while an answer is written, then the checked answer, its sources and rating. */
@Component({
    selector: 'dq-answer-panel',
    imports: [ElCard, ElChip, ElList, ElListItem, ElStack],
    templateUrl: './answer-panel.html',
    styleUrl: './answer-panel.scss',
    changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AnswerPanel {
    private readonly api = inject(ApiClient);

    /** Text received so far while streaming. */
    readonly streamingText = input('');
    /** The final answer, once `done` arrives. */
    readonly answer = input<QueryAnswer | null>(null);

    protected readonly text = computed((): string => this.answer()?.answer ?? this.streamingText());
    protected readonly streaming = computed((): boolean => this.answer() === null);
    protected readonly citations = computed((): CitationRow[] =>
        (this.answer()?.citations ?? []).map((c) => ({
            key: `${c.ordinal}-${c.chunkId}`,
            marker: `[${c.ordinal}]`,
            title: c.documentTitle,
            pages: pageLabel(c.pageStart, c.pageEnd),
            quote: c.quote,
        })),
    );
    protected readonly feedback = linkedSignal<QueryAnswer | null, FeedbackState>({
        source: this.answer,
        computation: () => ({ kind: 'none' }),
    });
    protected readonly saving = computed((): boolean => this.feedback().kind === 'saving');
    protected readonly chosen = computed((): FeedbackRating | null => {
        const state = this.feedback();
        return state.kind === 'saved' || state.kind === 'saving' ? state.rating : null;
    });

    protected rate(rating: FeedbackRating): void {
        const answer = this.answer();
        if (!answer) return;
        this.feedback.set({ kind: 'saving', rating });
        this.api.rate(answer.answerId, { rating }).subscribe({
            next: () => this.feedback.set({ kind: 'saved', rating }),
            error: () => this.feedback.set({ kind: 'error' }),
        });
    }
}

/** "p. 3", "pp. 3–4", or empty when the source has no page numbers. */
export function pageLabel(start?: number, end?: number): string {
    if (start === undefined) return '';
    return end !== undefined && end !== start ? `pp. ${start}–${end}` : `p. ${start}`;
}
