import { TestBed } from '@angular/core/testing';
import { type DevUser, type QueryAnswer } from '@docqa/contracts';
import { Subject, of } from 'rxjs';
import { ApiClient } from '../../core/api/api-client';
import { QueryRequestError, type QueryStreamUpdate } from '../../core/api/query-stream';
import { AskPage } from './ask-page';

const users: DevUser[] = [
    {
        subject: 'u_hr_1',
        displayName: 'u_hr_1',
        tenantId: 't',
        tenantName: 'demo',
        role: 'member',
        groups: ['hr'],
    },
];
const answer: QueryAnswer = {
    queryId: 'q-1',
    answerId: 'a-1',
    answer: 'Twenty days [1].',
    abstained: false,
    model: 'fake-llm',
    promptVersion: 'answer_v1',
    citations: [
        {
            ordinal: 1,
            documentId: 'd',
            documentTitle: 'Leave policy',
            documentVersionId: 'v',
            chunkId: 'c',
            quote: 'Twenty days.',
        },
    ],
};

function setup(devUsers: DevUser[] = users) {
    localStorage.clear();
    const stream = new Subject<QueryStreamUpdate>();
    const api = {
        devUsers: vi.fn(() => of(devUsers)),
        ask: vi.fn(() => stream),
        rate: vi.fn(),
    };
    TestBed.configureTestingModule({
        imports: [AskPage],
        providers: [{ provide: ApiClient, useValue: api }],
    });
    const fixture = TestBed.createComponent(AskPage);
    return { fixture, api, stream, el: fixture.nativeElement as HTMLElement };
}

async function type(fixture: ReturnType<typeof setup>['fixture'], value: string): Promise<void> {
    const input = (fixture.nativeElement as HTMLElement).querySelector(
        'input#question',
    ) as HTMLInputElement;
    input.value = value;
    input.dispatchEvent(new Event('input'));
    await fixture.whenStable();
}

function askButton(el: HTMLElement): HTMLButtonElement {
    return el.querySelector('button[type="submit"]') as HTMLButtonElement;
}

describe('AskPage', () => {
    it('needs a dev user and a question before asking', async () => {
        const { fixture, el } = setup();
        await fixture.whenStable();
        await type(fixture, 'How much leave?');
        expect(el.textContent).toContain('Choose a user to ask as.');
        expect(askButton(el).disabled).toBe(true);

        (el.querySelector('button[aria-label="Ask as u_hr_1 (hr)"]') as HTMLButtonElement).click();
        await fixture.whenStable();
        expect(el.textContent).toContain('Asking as u_hr_1.');
        expect(askButton(el).disabled).toBe(false);
    });

    it('shows text as it streams, then the answer and its sources', async () => {
        const { fixture, el, api, stream } = setup([]);
        await fixture.whenStable();
        await type(fixture, 'How much leave?');
        askButton(el).click();
        await fixture.whenStable();
        expect(api.ask).toHaveBeenCalledWith('How much leave?', expect.any(String));

        stream.next({
            kind: 'started',
            started: { queryId: 'q-1', requestId: 'r', replayed: false },
        });
        stream.next({ kind: 'delta', text: 'Twenty ' });
        stream.next({ kind: 'delta', text: 'days' });
        await fixture.whenStable();
        expect(el.querySelector('.answer-panel__text')?.textContent).toContain('Twenty days');

        stream.next({ kind: 'done', answer });
        stream.complete();
        await fixture.whenStable();
        expect(el.querySelector('.answer-panel__text')?.textContent).toContain('Twenty days [1].');
        expect(el.textContent).toContain('Leave policy');
    });

    it('shows a stream error with its reference', async () => {
        const { fixture, el, stream } = setup([]);
        await fixture.whenStable();
        await type(fixture, 'Q?');
        askButton(el).click();
        stream.next({
            kind: 'failed',
            error: {
                statusCode: 503,
                error: 'provider_unavailable',
                message: 'The AI service is down.',
                requestId: 'req-9',
            },
        });
        await fixture.whenStable();
        expect(el.querySelector('[role="alert"]')?.textContent).toContain(
            'The AI service is down.',
        );
        expect(el.textContent).toContain('req-9');
    });

    it('explains a refused request, e.g. the rate limit', async () => {
        const { fixture, el, stream } = setup([]);
        await fixture.whenStable();
        await type(fixture, 'Q?');
        askButton(el).click();
        stream.error(new QueryRequestError(429, undefined, 'req-7'));
        await fixture.whenStable();
        expect(el.textContent).toContain('Too many questions');
        expect(el.textContent).toContain('req-7');
    });

    it('flags questions over the length limit', async () => {
        const { fixture, el } = setup([]);
        await fixture.whenStable();
        await type(fixture, 'x'.repeat(2001));
        expect(el.querySelector('[role="alert"]')?.textContent).toContain('under 2000 characters');
        expect(askButton(el).disabled).toBe(true);
    });
});
