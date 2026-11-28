import {
    ChangeDetectionStrategy,
    Component,
    DestroyRef,
    computed,
    inject,
    signal,
} from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { type DevUser, type QueryAnswer } from '@docqa/contracts';
import { ElAlert } from '@docqa/ui/alert/alert';
import { ElButton } from '@docqa/ui/button/button';
import { ElChip } from '@docqa/ui/chip/chip';
import { ElFormError } from '@docqa/ui/form-error/form-error';
import { ElInput } from '@docqa/ui/input/input';
import { ElLabel } from '@docqa/ui/label/label';
import { ElStack } from '@docqa/ui/stack/stack';
import { type Subscription, catchError, of } from 'rxjs';
import { ApiClient } from '../../core/api/api-client';
import { type QueryStreamUpdate } from '../../core/api/query-stream';
import { DevSession } from '../../core/auth/dev-session';
import { AnswerPanel } from './components/answer-panel';
import { type AnswerState, failureState } from './ask-state';

export const MAX_QUESTION_LENGTH = 2000;

interface UserOption {
    subject: string;
    label: string;
}

@Component({
    selector: 'dq-ask-page',
    imports: [AnswerPanel, ElAlert, ElButton, ElChip, ElFormError, ElInput, ElLabel, ElStack],
    templateUrl: './ask-page.html',
    styleUrl: './ask-page.scss',
    changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AskPage {
    private readonly api = inject(ApiClient);
    private readonly session = inject(DevSession);
    private subscription: Subscription | undefined;

    protected readonly max = MAX_QUESTION_LENGTH;
    protected readonly question = signal('');
    protected readonly touched = signal(false);
    protected readonly state = signal<AnswerState>({ kind: 'idle' });
    protected readonly currentUser = this.session.user;

    /** Seeded users when the backend runs with AUTH_MODE=dev; empty otherwise. */
    private readonly devUsers = toSignal(this.api.devUsers().pipe(catchError(() => of([]))), {
        initialValue: [] as DevUser[],
    });
    protected readonly userOptions = computed((): UserOption[] =>
        this.devUsers().map((u) => ({
            subject: u.subject,
            label:
                u.groups.length > 0 ? `${u.displayName} (${u.groups.join(', ')})` : u.displayName,
        })),
    );
    protected readonly needsUser = computed(
        (): boolean => this.userOptions().length > 0 && this.currentUser() === null,
    );

    protected readonly length = computed(() => this.question().length);
    protected readonly error = computed((): string | null => {
        if (this.length() > this.max) return `Keep the question under ${this.max} characters.`;
        if (this.touched() && this.question().trim() === '') return 'Please enter a question.';
        return null;
    });
    protected readonly streaming = computed((): boolean => this.state().kind === 'streaming');
    protected readonly canAsk = computed(
        (): boolean =>
            !this.streaming() &&
            !this.needsUser() &&
            this.question().trim() !== '' &&
            this.length() <= this.max,
    );
    protected readonly streamedText = computed((): string => {
        const s = this.state();
        return s.kind === 'streaming' ? s.text : '';
    });
    protected readonly failure = computed((): { message: string; requestId?: string } | null => {
        const s = this.state();
        return s.kind === 'error' ? s : null;
    });
    protected readonly answer = computed((): QueryAnswer | null => {
        const s = this.state();
        return s.kind === 'answered' ? s.answer : null;
    });

    constructor() {
        inject(DestroyRef).onDestroy(() => this.subscription?.unsubscribe());
    }

    protected chooseUser(subject: string): void {
        this.session.select(subject);
    }

    protected ask(): void {
        this.touched.set(true);
        if (!this.canAsk()) return;
        this.subscription?.unsubscribe();
        this.state.set({ kind: 'streaming', text: '' });
        // A new key per question; a retry of this request would reuse it and get a replay.
        this.subscription = this.api.ask(this.question().trim(), crypto.randomUUID()).subscribe({
            next: (update) => this.apply(update),
            error: (err: unknown) => this.state.set(failureState(err)),
            complete: () => {
                if (this.state().kind === 'streaming') {
                    this.state.set({ kind: 'error', message: 'The answer stream ended early.' });
                }
            },
        });
    }

    protected stop(): void {
        this.subscription?.unsubscribe();
        this.state.set({ kind: 'idle' });
    }

    private apply(update: QueryStreamUpdate): void {
        const current = this.state();
        switch (update.kind) {
            case 'started':
                return;
            case 'delta':
                if (current.kind === 'streaming') {
                    this.state.set({ kind: 'streaming', text: current.text + update.text });
                }
                return;
            case 'done':
                this.state.set({ kind: 'answered', answer: update.answer });
                return;
            case 'failed':
                this.state.set({
                    kind: 'error',
                    message: update.error.message,
                    requestId: update.error.requestId,
                });
                return;
        }
    }
}
