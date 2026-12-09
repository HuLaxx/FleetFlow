import { expect, test, type Page, type Route } from '@playwright/test';

/**
 * Browser tests for the operator dashboard's loading, empty and error states
 * and for the accessibility fixes (dialog focus, skip link, menu state, 404).
 *
 * The "offline" test uses no mocks: in CI no FastAPI is running, so the
 * Next.js tRPC handler really fails to reach it. The other tests answer the
 * browser's tRPC batch requests with small fixtures (synthetic data).
 */

test.setTimeout(120_000);

const ORDERS = [
  { id: 'o-1', order_number: 'ORD-1001', status: 'pending', customer: { name: 'Clyde Bakery' }, delivery_address: '12 Argyle St', time_window: '09:00 – 11:00', priority: 2, total_weight_kg: 12 },
  { id: 'o-2', order_number: 'ORD-1002', status: 'in_transit', customer: { name: 'Merchant City Deli' }, delivery_address: '40 Candleriggs', time_window: '10:00 – 12:00', priority: 4, total_weight_kg: 30 },
  { id: 'o-3', order_number: 'ORD-1003', status: 'delivered', customer: { name: 'West End Books' }, delivery_address: '5 Byres Rd', time_window: '08:00 – 09:00', priority: 3, total_weight_kg: 4 },
];
const DRIVERS = [
  { id: 'd-1', employee_id: 'E1', name: 'Ada Lovelace', status: 'available', rating: 4.8, vehicle: { vehicle_number: 'VAN-01' }, depot: { name: 'Glasgow Central' } },
  { id: 'd-2', employee_id: 'E2', name: 'Alan Turing', status: 'on_route', rating: null, vehicle: null, depot: null },
];

type Fixtures = Record<string, unknown>;

const FULL: Fixtures = {
  'orders.getAll': ORDERS,
  'drivers.getAll': DRIVERS,
  'orders.getStats': { total_active: 2 },
  'drivers.getStats': { active_count: 2, availability_percentage: 50 },
  'routes.getStats': { routes_in_progress: 1, avg_stop_time_minutes: 7.6 },
  'depots.getAll': [],
};

const EMPTY: Fixtures = {
  'orders.getAll': [],
  'drivers.getAll': [],
  'orders.getStats': { total_active: 0 },
  'drivers.getStats': { active_count: 0, availability_percentage: 0 },
  'routes.getStats': { routes_in_progress: 0 },
  'depots.getAll': [],
};

/** Answer tRPC httpBatchLink requests (superjson envelope) from fixtures. */
async function mockTrpc(page: Page, fixtures: Fixtures, delayMs = 0) {
  await page.route('**/api/trpc/**', async (route: Route) => {
    const url = new URL(route.request().url());
    const procedures = decodeURIComponent(url.pathname.split('/api/trpc/')[1] ?? '').split(',');
    if (delayMs) await new Promise(resolve => setTimeout(resolve, delayMs));
    const body = procedures.map(path => (path in fixtures
      ? { result: { data: { json: fixtures[path] } } }
      : { error: { json: { message: `no fixture for ${path}`, code: -32004, data: { code: 'NOT_FOUND', httpStatus: 404, path } } } }));
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await page.route('**/api/health', route => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'healthy' }),
  }));
}

async function openDashboard(page: Page) {
  await page.goto('/demo/live', { waitUntil: 'domcontentloaded' });
  // The branded intro lifts after 2.4 s; wait so it never covers a click.
  await expect(page.getByRole('dialog', { name: 'FleetFlow opening screen' })).toHaveCount(0, { timeout: 30_000 });
}

test('offline API: panels show errors with retry, stats show "Unavailable", never zeros', async ({ page }) => {
  await openDashboard(page);

  const ordersError = page.getByTestId('orders-error');
  await expect(ordersError).toBeVisible({ timeout: 60_000 });
  await expect(ordersError).toHaveAttribute('role', 'alert');
  await expect(ordersError).toContainText('Orders could not be loaded');
  await expect(ordersError).toContainText(/unreachable|returned an error|could not be loaded/);
  await expect(page.getByTestId('drivers-error')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('orders-panel')).toHaveAttribute('data-state', 'error');

  const stats = page.getByTestId('dashboard-stat');
  await expect(stats).toHaveCount(4);
  for (let i = 0; i < 4; i += 1) {
    await expect(stats.nth(i)).toHaveAttribute('data-state', 'unavailable', { timeout: 30_000 });
  }
  await expect(page.getByTestId('dashboard-stats')).not.toContainText(/^0$|\b0\b/);
  await expect(page.getByTestId('dashboard-api-health')).toHaveText('API offline', { timeout: 30_000 });
  await expect(page.getByTestId('demo-api-status')).toContainText('API offline');

  // Filters are disabled: there is nothing to filter.
  for (const button of await page.getByRole('group', { name: 'Filter orders by status' }).getByRole('button').all()) {
    await expect(button).toBeDisabled();
  }

  // Retry really re-requests the data and lands back in the error state.
  const retried = page.waitForRequest(request => request.url().includes('/api/trpc/') && request.url().includes('orders.getAll'));
  await ordersError.getByRole('button', { name: /try again/i }).click();
  await retried;
  await expect(page.getByTestId('orders-error')).toBeVisible({ timeout: 30_000 });
});

test('slow API: skeletons are announced, then data renders and filters report aria-pressed', async ({ page }) => {
  await mockTrpc(page, FULL, 4_000);
  await page.goto('/demo/live', { waitUntil: 'domcontentloaded' });

  const loading = page.getByTestId('orders-loading');
  await expect(loading).toBeVisible({ timeout: 60_000 });
  await expect(loading).toHaveAttribute('role', 'status');
  await expect(loading).toHaveAttribute('aria-busy', 'true');
  await expect(page.getByRole('status').filter({ hasText: 'Loading orders' })).toHaveCount(1);
  await expect(page.getByTestId('dashboard-stat').first()).toHaveAttribute('data-state', 'loading');

  await expect(page.getByRole('dialog', { name: 'FleetFlow opening screen' })).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByTestId('order-row')).toHaveCount(3, { timeout: 30_000 });
  await expect(page.getByTestId('driver-row')).toHaveCount(2);
  await expect(page.getByTestId('orders-loading')).toHaveCount(0);
  await expect(page.getByTestId('dashboard-stats')).toContainText('8m');
  await expect(page.getByTestId('dashboard-api-health')).toHaveText('API online');

  const filters = page.getByRole('group', { name: 'Filter orders by status' });
  const inTransit = filters.getByRole('button', { name: /in transit/i });
  await expect(inTransit).toHaveAttribute('aria-pressed', 'false');
  await inTransit.click();
  await expect(inTransit).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('order-row')).toHaveCount(1);
  await expect(page.getByTestId('order-row')).toContainText('ORD-1002');

  // A filter that matches nothing says so, and offers the way back.
  const delayed = filters.getByRole('button', { name: /delayed/i });
  await delayed.click();
  await expect(delayed).toHaveAttribute('aria-pressed', 'true');
  await expect(inTransit).toHaveAttribute('aria-pressed', 'false');
  await expect(page.getByTestId('orders-filtered-empty')).toContainText('No delayed orders');
  await page.getByRole('button', { name: 'Clear filter' }).click();
  await expect(page.getByTestId('order-row')).toHaveCount(3);

  // Driver without a name or rating falls back honestly.
  await expect(page.getByTestId('driver-row').nth(1)).toContainText('Unrated');
  await expect(page.getByTestId('driver-row').nth(1)).toContainText('No vehicle assigned');
});

test('empty API: empty states are distinct from errors', async ({ page }) => {
  await mockTrpc(page, EMPTY);
  await openDashboard(page);

  await expect(page.getByTestId('orders-empty')).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId('orders-empty')).toContainText('No orders for today');
  await expect(page.getByTestId('drivers-empty')).toContainText('No drivers registered');
  await expect(page.getByTestId('orders-error')).toHaveCount(0);
  await expect(page.getByRole('alert').filter({ hasText: /could not be loaded/ })).toHaveCount(0);
  // A real zero from the API is shown as 0, unlike the offline case.
  await expect(page.getByTestId('dashboard-stat').first()).toHaveAttribute('data-state', 'value');
});

test('optimization dialog: focus moves in, Tab is trapped, Escape closes and restores focus', async ({ page }) => {
  await mockTrpc(page, FULL);
  await openDashboard(page);

  const opener = page.getByRole('button', { name: 'Run Optimization' });
  await opener.click();
  const dialog = page.getByRole('dialog', { name: 'Optimize Routes' });
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAttribute('aria-modal', 'true');
  await expect(dialog.getByLabel('Delivery Date')).toBeFocused();
  await expect(dialog.getByLabel('Depot')).toBeDisabled();
  await expect(dialog).toContainText('No active depots were returned by the backend.');

  for (let i = 0; i < 4; i += 1) {
    await page.keyboard.press('Tab');
    const inside = await dialog.evaluate(element => element.contains(document.activeElement));
    expect(inside).toBe(true);
  }
  await page.keyboard.press('Shift+Tab');
  expect(await dialog.evaluate(element => element.contains(document.activeElement))).toBe(true);

  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(opener).toBeFocused();
});

test('unknown route renders an accessible 404 with real destinations', async ({ page }) => {
  const response = await page.goto('/no-such-route', { waitUntil: 'domcontentloaded' });
  expect(response?.status()).toBe(404);
  await expect(page.getByRole('heading', { level: 1, name: 'This stop is not on any route.' })).toBeVisible({ timeout: 60_000 });
  const suggestions = page.getByRole('navigation', { name: 'Suggested pages' });
  await expect(suggestions.getByRole('link', { name: 'Back to home' })).toHaveAttribute('href', '/');
  await expect(suggestions.getByRole('link', { name: 'Open the Dispatch Lab' })).toHaveAttribute('href', '/demo');
});

test('skip link jumps to main content and the current page is marked in navigation', async ({ page }) => {
  await page.goto('/architecture', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('dialog', { name: 'FleetFlow opening screen' })).toHaveCount(0, { timeout: 30_000 });

  const skip = page.getByRole('link', { name: 'Skip to main content' });
  await expect(skip).toHaveCount(1);
  await skip.focus();
  // Hidden off-screen until focused, then slides into view.
  await expect.poll(async () => (await skip.boundingBox())?.y ?? -1).toBeGreaterThanOrEqual(0);
  await page.keyboard.press('Enter');
  await expect(page.locator('main#main-content')).toBeFocused();
  await expect(page.locator('main')).toHaveCount(1);

  await expect(
    page.getByRole('navigation', { name: 'Main', exact: true }).getByRole('link', { name: 'Architecture' }),
  ).toHaveAttribute('aria-current', 'page');
});

test('mobile menu button exposes its name and expanded state', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('dialog', { name: 'FleetFlow opening screen' })).toHaveCount(0, { timeout: 30_000 });

  const toggle = page.getByRole('button', { name: 'Open menu' });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.click();
  const close = page.getByRole('button', { name: 'Close menu' });
  await expect(close).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByRole('navigation', { name: 'Main (mobile)' })).toBeVisible();
});
