import { TestBed } from '@angular/core/testing';
import { type QueryAnswer } from '@docqa/contracts';
import { of, throwError } from 'rxjs';
import { ApiClient } from '../../../core/api/api-client';
import { AnswerPanel, pageLabel } from './answer-panel';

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
            pageStart: 3,
            pageEnd: 4,
            quote: 'Twenty days.',
        },
    ],
};

function setup(
    rate: ReturnType<typeof vi.fn> = vi.fn(() => of({ answerId: 'a-1', rating: 'up' })),
) {
    TestBed.configureTestingModule({
        imports: [AnswerPanel],
        providers: [{ provide: ApiClient, useValue: { rate } }],
    });
    const fixture = TestBed.createComponent(AnswerPanel);
    return { fixture, rate, el: fixture.nativeElement as HTMLElement };
}

function chip(el: HTMLElement, name: string): HTMLButtonElement {
    return [...el.querySelectorAll('button')].find(
        (b) => b.textContent?.trim() === name,
    ) as HTMLButtonElement;
}

describe('AnswerPanel', () => {
    it('shows streamed text without sources or rating', async () => {
        const { fixture, el } = setup();
        fixture.componentRef.setInput('streamingText', 'Twen');
        await fixture.whenStable();
        expect(el.textContent).toContain('Twen');
        expect(el.querySelector('el-list')).toBeNull();
        expect(el.textContent).not.toContain('Was this helpful?');
    });

    it('lists the sources with their pages and saves a rating', async () => {
        const { fixture, el, rate } = setup();
        fixture.componentRef.setInput('answer', answer);
        await fixture.whenStable();
        expect(el.textContent).toContain('Leave policy');
        expect(el.textContent).toContain('pp. 3–4');

        chip(el, 'Helpful').click();
        await fixture.whenStable();
        expect(rate).toHaveBeenCalledWith('a-1', { rating: 'up' });
        expect(el.textContent).toContain('Thanks: saved as helpful.');
    });

    it('says when a rating could not be saved', async () => {
        const { fixture, el } = setup(vi.fn(() => throwError(() => new Error('down'))));
        fixture.componentRef.setInput('answer', answer);
        await fixture.whenStable();
        chip(el, 'Not helpful').click();
        await fixture.whenStable();
        expect(el.querySelector('[role="alert"]')?.textContent).toContain('could not be saved');
    });

    it('explains an abstention', async () => {
        const { fixture, el } = setup();
        fixture.componentRef.setInput('answer', { ...answer, abstained: true, citations: [] });
        await fixture.whenStable();
        expect(el.textContent).toContain(
            'None of the documents you can read answer this question.',
        );
    });
});

describe('pageLabel', () => {
    it('formats single pages, ranges and missing pages', () => {
        expect(pageLabel(2, 2)).toBe('p. 2');
        expect(pageLabel(2)).toBe('p. 2');
        expect(pageLabel(2, 5)).toBe('pp. 2–5');
        expect(pageLabel()).toBe('');
    });
});
