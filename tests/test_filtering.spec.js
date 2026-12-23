import { test, expect } from '@playwright/test';

function hourStamp(base, hours) {
  return new Date(base.getTime() + hours * 3600 * 1000).toISOString().replace('.000Z', 'Z');
}

function samplePayload(range) {
  const latest = new Date('2026-12-23T13:00:00Z');
  const historyHours = range === '24H' ? 24 : range === '7D' ? 24 * 7 : 24 * 20;
  const timeseries = [];
  for (let h = -historyHours; h <= 24; h++) {
    const ts = hourStamp(latest, h);
    const demand = 30 + (h % 6) * 0.4;
    const carbon = demand * 80;
    timeseries.push({
      timestamp: ts,
      energy_draw: {
        actual: h <= 0 ? Number(demand.toFixed(2)) : null,
        predicted: h >= 0 ? Number((demand + 0.2).toFixed(2)) : null,
      },
      carbon_emissions: {
        actual: h <= 0 ? Number(carbon.toFixed(2)) : null,
        predicted: h >= 0 ? Number((carbon + 10).toFixed(2)) : null,
      },
    });
  }
  return {
    metadata: {
      timezone: 'UTC',
      latest_actual: hourStamp(latest, 0),
      units: { energy_draw: 'GW', carbon_emissions: 'tCO2/h' },
      forecast_accuracy: {
        energy: { mae: 1.6, baseline_mae: 1.9, method: 'xgboost' },
        carbon: { mae: 180, baseline_mae: 210, method: 'xgboost' },
        backtest_days: 14,
      },
    },
    timeseries,
    active_alerts: [],
  };
}

test('one-page dashboard filters and sources', async ({ page }) => {
  await page.route('**/api/v1/metrics/timeseries**', async (route) => {
    const url = new URL(route.request().url());
    const range = url.searchParams.get('range') || '24H';
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(samplePayload(range)),
    });
  });

  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'EcoShift' })).toBeVisible();
  await expect(page.getByText("Great Britain's electricity demand and CO2")).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Demand now' })).toBeVisible();
  await expect(page.locator('.recharts-surface')).toBeVisible();

  await expect(page.getByRole('button', { name: '24 hours' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: '7 days' }).click();
  await expect(page.getByRole('button', { name: '7 days' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'This month' }).click();
  await expect(page.getByRole('button', { name: 'This month' })).toHaveAttribute('aria-pressed', 'true');

  await page.getByRole('button', { name: 'CO2' }).click();
  await expect(page.getByRole('button', { name: 'CO2' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByText('tonnes CO2 per hour')).toBeVisible();

  await page.getByText('Where the numbers come from').click();
  await expect(page.getByText('Elexon for the last day')).toBeVisible();
  await expect(page.getByText('Carbon Intensity API')).toBeVisible();
});
