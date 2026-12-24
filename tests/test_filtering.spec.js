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
  await expect(page.getByRole('button', { name: '英國' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('heading', { name: '每度電的二氧化碳' })).toBeVisible();
  await expect(page.getByRole('heading', { name: '現在用電' })).toBeVisible();
  await expect(page.locator('.recharts-surface')).toBeVisible();

  await expect(page.getByRole('button', { name: '過去 24 小時' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: '7 天' }).click();
  await expect(page.getByRole('button', { name: '7 天' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: '這個月' }).click();
  await expect(page.getByRole('button', { name: '這個月' })).toHaveAttribute('aria-pressed', 'true');

  await page.getByRole('button', { name: '二氧化碳' }).click();
  await expect(page.getByRole('button', { name: '二氧化碳' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByText('公噸 CO2/小時')).toBeVisible();

  await page.getByText('資料來源與說明').click();
  await expect(page.getByText('過去一天取自 Elexon')).toBeVisible();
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
  await expect(page.getByText('開著一個多小時後出現')).toBeVisible();
  await expect(page.locator('.recharts-surface')).toHaveCount(1);
  await expect(page.getByText('無法更新即時負載與尖峰預測。')).toBeVisible();

  payload.readings_24h = [100, 80, 60, 40, 20, 0].map((minutes) => reading(minutes, 27));
  await page.reload();
  await expect(page.locator('.recharts-surface')).toHaveCount(2);
});

test('the last 24 hours keep their axis whenever the readings start', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-24T13:20:00+08:00'));
  const at = (time) => ({ time: `2026-12-24T${time}:00+08:00`, load_gw: 27 });
  const payload = {
    latest: { time: '2026-12-24T13:00:00+08:00', load_gw: 27, groups: [] }, forecast: null, yesterday: null,
    readings_24h: ['01:10', '01:20', '02:00', '12:00', '12:30', '13:00'].map(at),
    daily_history: [], month_comparison: null, problems: [],
  };
  await page.route('**/api/v1/taiwan', (route) => route.fulfill({ json: payload }));
  await page.goto('/');
  const hours = page.locator('.recharts-xAxis-tick-labels text');
  await expect(hours).toHaveText(['15:00', '18:00', '21:00', '00:00', '03:00', '06:00', '09:00', '12:00']);
  await expect(page.getByText('沒有資料')).toHaveCount(2);
  payload.readings_24h = ['11:30', '11:45', '12:00', '12:30', '12:45', '13:00'].map(at);
  await page.reload();
  await expect(hours).toHaveCount(8);
  await expect(page.getByText('沒有資料')).toHaveCount(1);
});
