import { type Page } from '@playwright/test';

export const healthy = {
    status: 'ok',
    info: { database: { status: 'up' }, aiService: { status: 'up' } },
    error: {},
};
export const degraded = {
    status: 'error',
    info: { database: { status: 'up' } },
    error: { aiService: { status: 'down', message: 'timeout' } },
};

export const devUsers = [
    {
        subject: 'u_hr_1',
        displayName: 'u_hr_1',
        tenantId: 't-1',
        tenantName: 'tenant_demo',
        role: 'member',
        groups: ['hr'],
    },
    {
        subject: 'u_eng_1',
        displayName: 'u_eng_1',
        tenantId: 't-1',
        tenantName: 'tenant_demo',
        role: 'member',
        groups: [],
    },
];

export const answer = {
    queryId: 'q-1',
    answerId: '0193b0a2-7c1e-7d3a-9f00-1a2b3c4d5e6f',
    answer: 'Employees get 20 days of annual leave [1].',
    abstained: false,
    model: 'fake-llm',
    promptVersion: 'answer_v1',
    citations: [
        {
            ordinal: 1,
            documentId: 'd-1',
            documentTitle: 'Leave policy',
            documentVersionId: 'v-1',
            chunkId: 'c-1',
            pageStart: 2,
            quote: 'Full-time employees receive 20 days of paid annual leave.',
        },
    ],
};

/** The server-sent events of one streamed answer. */
export function answerStream(): string {
    const event = (name: string, data: unknown): string =>
        `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
    return [
        event('query', { queryId: 'q-1', requestId: 'req-e2e', replayed: false }),
        ': ping\n\n',
        event('delta', { text: 'Employees get 20 days ' }),
        event('delta', { text: 'of annual leave [1].' }),
        event('done', answer),
    ].join('');
}

/** Mocks the backend; records the headers of each API request. */
export async function mockApi(
    page: Page,
    readiness: { body: unknown; status: number } = { body: healthy, status: 200 },
): Promise<Record<string, string>[]> {
    const seen: Record<string, string>[] = [];
    await page.route('**/api/v1/**', async (route) => {
        const req = route.request();
        seen.push(req.headers());
        if (req.url().includes('/health/ready')) {
            return route.fulfill({ status: readiness.status, json: readiness.body });
        }
        if (req.url().includes('/info')) {
            return route.fulfill({
                json: { service: 'docqa-backend', version: '0.0.1', environment: 'test' },
            });
        }
        if (req.url().endsWith('/dev/users')) {
            return route.fulfill({ json: devUsers });
        }
        if (req.url().endsWith('/queries') && req.method() === 'QUERY') {
            return route.fulfill({
                status: 200,
                headers: { 'Content-Type': 'text/event-stream' },
                body: answerStream(),
            });
        }
        if (req.url().includes('/feedback') && req.method() === 'PUT') {
            const body = req.postDataJSON() as { rating: string };
            return route.fulfill({ json: { answerId: answer.answerId, rating: body.rating } });
        }
        return route.fulfill({ json: { status: 'ok' } });
    });
    return seen;
}
