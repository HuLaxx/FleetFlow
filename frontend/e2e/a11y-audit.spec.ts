import { appendFileSync, existsSync, readFileSync } from 'node:fs';
import { expect, test, type Page } from '@playwright/test';

/**
 * axe-core WCAG 2.1 A/AA audit.
 *
 * axe-core is not a frontend dependency: CI installs a pinned copy outside the
 * lockfile and passes its path in AXE_SOURCE. Without it the audit is skipped.
 *
 * GATED pages must have zero "serious" or "critical" violations: they are the
 * pages this accessibility pass changed (dashboard in every data state, 404).
 * REPORTED pages are audited and written to the summary so the remaining work
 * is visible, but they do not fail the run.
 */

const AXE_SOURCE = process.env.AXE_SOURCE;
// One JSON line per audited page (a retried test simply appends a newer line).
const REPORT = process.env.AXE_REPORT || 'axe-report.jsonl';
const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];

interface AxeNode { target: string[] }
interface AxeViolation { id: string; impact: string | null; help: string; nodes: AxeNode[] }

interface PageResult {
  name: string;
  path: string;
  gated: boolean;
  violations: { id: string; impact: string | null; help: string; nodes: number; targets: string[] }[];
}

test.skip(!AXE_SOURCE || !existsSync(AXE_SOURCE), 'set AXE_SOURCE to axe.min.js to run the accessibility audit');
test.setTimeout(120_000);

async function settle(page: Page) {
  await expect(page.getByRole('dialog', { name: 'FleetFlow opening screen' })).toHaveCount(0, { timeout: 30_000 });
  await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => undefined);
  // Let entrance animations finish so contrast is measured on final colours.
  await page.waitForTimeout(1_500);
}

async function audit(page: Page, name: string, path: string, gated: boolean) {
  await page.addScriptTag({ content: readFileSync(AXE_SOURCE!, 'utf8') });
  const violations = await page.evaluate(async (tags) => {
    const { axe } = window as unknown as {
      axe: { run: (context: Document, options: object) => Promise<{ violations: AxeViolation[] }> };
    };
    const result = await axe.run(document, { runOnly: { type: 'tag', values: tags }, resultTypes: ['violations'] });
    return result.violations;
  }, TAGS);
  const entry: PageResult = {
    name,
    path,
    gated,
    violations: violations.map(v => ({
      id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length,
      targets: v.nodes.slice(0, 5).map(n => n.target.join(' ')),
    })),
  };
  appendFileSync(REPORT, `${JSON.stringify({ axeTags: TAGS, ...entry })}\n`);
  return entry;
}

function blocking(entry: PageResult) {
  return entry.violations.filter(v => v.impact === 'serious' || v.impact === 'critical');
}

async function mockData(page: Page, empty: boolean) {
  await page.route('**/api/trpc/**', async route => {
    const url = new URL(route.request().url());
    const procedures = decodeURIComponent(url.pathname.split('/api/trpc/')[1] ?? '').split(',');
    const data: Record<string, unknown> = {
      'orders.getAll': empty ? [] : [{ id: 'o-1', order_number: 'ORD-1', status: 'in_transit', customer: { name: 'Sample customer' }, delivery_address: '1 Sample St', time_window: '09:00 – 10:00', priority: 4, total_weight_kg: 5 }],
      'drivers.getAll': empty ? [] : [{ id: 'd-1', employee_id: 'E1', name: 'Sample Driver', status: 'available', rating: 4.5, vehicle: { vehicle_number: 'VAN-1' }, depot: { name: 'Depot' } }],
      'orders.getStats': { total_active: empty ? 0 : 1 },
      'drivers.getStats': { active_count: empty ? 0 : 1, availability_percentage: 100 },
      'routes.getStats': { routes_in_progress: 0, avg_stop_time_minutes: 6 },
    };
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(procedures.map(p => ({ result: { data: { json: data[p] ?? null } } }))),
    });
  });
}

test('dashboard with API offline (error states) has no serious or critical violations', async ({ page }) => {
  await page.goto('/demo/live', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('orders-error')).toBeVisible({ timeout: 60_000 });
  await settle(page);
  const entry = await audit(page, 'Dashboard: API offline', '/demo/live', true);
  expect(blocking(entry), JSON.stringify(blocking(entry), null, 2)).toEqual([]);
});

test('dashboard with data has no serious or critical violations', async ({ page }) => {
  await mockData(page, false);
  await page.goto('/demo/live', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('order-row')).toHaveCount(1, { timeout: 60_000 });
  await settle(page);
  const entry = await audit(page, 'Dashboard: with data (synthetic)', '/demo/live', true);
  expect(blocking(entry), JSON.stringify(blocking(entry), null, 2)).toEqual([]);
});

test('dashboard empty state has no serious or critical violations', async ({ page }) => {
  await mockData(page, true);
  await page.goto('/demo/live', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('orders-empty')).toBeVisible({ timeout: 60_000 });
  await settle(page);
  const entry = await audit(page, 'Dashboard: empty', '/demo/live', true);
  expect(blocking(entry), JSON.stringify(blocking(entry), null, 2)).toEqual([]);
});

test('404 page has no serious or critical violations', async ({ page }) => {
  await page.goto('/no-such-route', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('not-found')).toBeVisible({ timeout: 60_000 });
  await settle(page);
  const entry = await audit(page, '404', '/no-such-route', true);
  expect(blocking(entry), JSON.stringify(blocking(entry), null, 2)).toEqual([]);
});

for (const [name, path] of [
  ['Home', '/'],
  ['Dispatch Lab', '/demo'],
  ['GPS console', '/tracking'],
  ['Architecture', '/architecture'],
  ['Tech stack', '/tech-stack'],
  ['Portfolio', '/portfolio'],
] as const) {
  test(`report: ${name} (${path})`, async ({ page }) => {
    await page.goto(path, { waitUntil: 'domcontentloaded' });
    await settle(page);
    const entry = await audit(page, name, path, false);
    test.info().annotations.push({ type: 'axe', description: `${blocking(entry).length} serious/critical rule(s)` });
  });
}
