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
  await page.getByRole('button', { name: '英國' }).click();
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

test('Taiwan opens first', async ({ page }) => {
  const latest = Date.parse('2026-12-24T01:10:00+08:00');
  const reading = (minutes, load) => ({ time: new Date(latest - minutes * 60000).toISOString(), load_gw: load });
  const payload = {
    latest: {
      time: '2026-12-24T01:10:00+08:00', load_gw: 26, total_generation_gw: 26,
      groups: [
        { key: 'gas', label: '燃氣', gw: 20, share: 76.9 }, { key: 'wind', label: '風力', gw: 6, share: 23.1 },
        { key: 'solar', label: '太陽能', gw: 0, share: 0 }, { key: 'nuclear', label: '核能', gw: 0, share: 0 },
      ],
    },
    forecast: { peak_gw: 32.5, reserve_gw: 2.6, reserve_rate: 8, hour_range: '13:00-16:00' },
    yesterday: { date: '2026-12-23', peak_gw: 32 },
    readings_24h: [reading(0, 26)],
    daily_history: [{ date: '2026-11-28', peak_gw: 30, reserve_rate: 20 }, { date: '2026-11-29', peak_gw: 31, reserve_rate: 21 }],
    month_comparison: null,
    problems: ['無法更新即時負載與尖峰預測。'],
  };
  await page.route('**/api/v1/taiwan', (route) => route.fulfill({ json: payload }));
  await page.goto('/');
  await expect(page.getByText('26.0 GW', { exact: true })).toBeVisible();
  await expect(page.getByText('今天尖峰的 80%')).toBeVisible();
  await expect(page.getByText('吃緊')).toBeVisible();
  await expect(page.getByText('太陽能')).toBeVisible();
  await expect(page.getByText('核能')).toHaveCount(0);
  await expect(page.getByText('一個多小時後就有圖')).toBeVisible();
  await expect(page.getByText('無法更新即時負載與尖峰預測。')).toBeVisible();

  payload.readings_24h = [100, 80, 60, 40, 20, 0].map((minutes) => reading(minutes, 27));
  await page.reload();
  await expect(page.locator('.recharts-surface')).toHaveCount(2);
});
