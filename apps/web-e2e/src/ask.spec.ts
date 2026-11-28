import { expect, test } from '@playwright/test';
import { mockApi } from './support/mock-api';

test('asks as a dev user, streams the answer with its source, and rates it', async ({ page }) => {
    const seen = await mockApi(page);
    await page.goto('/ask');

    await page.getByRole('button', { name: 'Ask as u_hr_1 (hr)' }).click();
    await expect(page.getByText('Asking as u_hr_1.')).toBeVisible();
    await page.getByLabel('Your question').fill('How many days of annual leave do employees get?');
    await page.getByRole('button', { name: 'Ask', exact: true }).click();

    await expect(page.getByText('Employees get 20 days of annual leave [1].')).toBeVisible();
    const sources = page.getByRole('list', { name: 'Sources' });
    await expect(sources.getByText('Leave policy')).toBeVisible();
    await expect(sources.getByText('p. 2')).toBeVisible();

    await page.getByRole('button', { name: 'Helpful', exact: true }).click();
    await expect(page.getByText('Thanks: saved as helpful.')).toBeVisible();

    const asked = seen.find((headers) => headers['idempotency-key'] !== undefined);
    expect(asked?.['x-docqa-dev-user']).toBe('u_hr_1');
});
