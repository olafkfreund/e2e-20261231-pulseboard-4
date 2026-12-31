// Criterion (AC#12): the dashboard updates at least every 5 seconds;
// user text (e.g. a monitor name containing HTML) never runs as HTML.
import { test, expect } from '@playwright/test';

const HTML_NAME = '<img src=x onerror="window.__xss=1"><b>bold</b>';

test.describe('pulseboard dashboard: escaping and refresh', () => {
  test('monitor name containing HTML is rendered as text', async ({ page, request }) => {
    const res = await request.post('/api/monitors', {
      data: { name: HTML_NAME, url: 'http://127.0.0.1:9/', interval_seconds: 60 },
    });
    expect(res.ok()).toBeTruthy();

    await page.goto('/');

    // The literal markup is visible as text.
    await expect(
      page.getByRole('row').filter({ hasText: HTML_NAME }).filter({
        has: page.getByRole('button', { name: /pause/i }),
      }),
    ).toBeVisible();

    // No element was created from the name, and no script handler ran.
    // TODO: CSS locators used because injected elements have no role/test id.
    await expect(page.locator('img[src="x"]')).toHaveCount(0);
    await expect(page.locator('b', { hasText: 'bold' })).toHaveCount(0);
    const xss = await page.evaluate(() => window.__xss);
    expect(xss).toBeUndefined();
  });

  test('page refreshes itself within 5 seconds', async ({ page, request }) => {
    await page.goto('/');

    const name = 'refresh-check-monitor';
    const res = await request.post('/api/monitors', {
      data: { name, url: 'http://127.0.0.1:9/', interval_seconds: 60 },
    });
    expect(res.ok()).toBeTruthy();

    // No manual reload: the new monitor must appear within 5 seconds.
    await expect(
      page.getByRole('row').filter({ hasText: name }).filter({
        has: page.getByRole('button', { name: /pause/i }),
      }),
    ).toBeVisible({ timeout: 5000 });
  });
});
