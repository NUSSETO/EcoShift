import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  ReferenceArea,
} from 'recharts';
import { useChartColors } from '../chartColors';
import { ONE_HOUR_MS, formatTwClock, formatTwMonthDayClock, twHourTicks } from '../taiwanTime';

const DASH = '\u2013';

// Fixed colors per generation group: renewables in green/yellow/blue, fossil in warm/gray.
const GROUP_COLORS = {
  wind: '#16a34a',
  solar: '#eab308',
  hydro: '#0284c7',
  gas: '#ea580c',
  coal: '#64748b',
  nuclear: '#7c3aed',
  cogen: '#d97706',
  storage: '#0d9488',
  other: '#94a3b8',
};

function finite(value) {
  return typeof value === 'number' && Number.isFinite(value);
}

function reserveBand(rate) {
  if (!finite(rate)) return null;
  if (rate >= 10) return { label: '充裕', tone: 'good' };
  if (rate >= 6) return { label: '吃緊', tone: 'warn' };
  return { label: '警戒', tone: 'bad' };
}

function peakComparisonNote(forecast, yesterday) {
  const parts = [];
  if (forecast?.hour_range) {
    parts.push(forecast.hour_range.replace('-', '\u2013'));
  }
  if (finite(forecast?.peak_gw) && finite(yesterday?.peak_gw)) {
    const diff = forecast.peak_gw - yesterday.peak_gw;
    if (Math.abs(diff) < 0.05) {
      parts.push('與昨天尖峰相近');
    } else {
      const amount = Math.abs(diff).toFixed(1);
      parts.push(diff > 0 ? `比昨天高 ${amount} GW` : `比昨天低 ${amount} GW`);
    }
  }
  return parts.join('・') || DASH;
}

function monthComparisonSentence(comp) {
  if (!comp) return '';
  if (!finite(comp.latest_avg_peak_gw) || !finite(comp.prev_year_avg_peak_gw)) return '';
  const [yearStr, monthStr] = String(comp.latest_month || '').split('-');
  const monthNum = Number(monthStr);
  if (!yearStr || !monthNum) return '';

  const cur = comp.latest_avg_peak_gw;
  const prev = comp.prev_year_avg_peak_gw;
  const diff = cur - prev;
  const pct = prev > 0 ? (diff / prev) * 100 : null;

  if (Math.abs(diff) < 0.05) {
    return `${yearStr} 年 ${monthNum} 月每日尖峰平均 ${cur.toFixed(1)} GW，與去年同月相近。`;
  }
  const dir = diff > 0 ? '高' : '低';
  const sign = diff > 0 ? '+' : '-';
  const pctText = finite(pct) ? `（${sign}${Math.abs(pct).toFixed(1)}%）` : '';
  return `${yearStr} 年 ${monthNum} 月每日尖峰平均 ${cur.toFixed(1)} GW，比去年同月${dir} ${Math.abs(diff).toFixed(1)} GW${pctText}。`;
}

// The last 24 hours up to now, whenever the readings start. Taipower only tells the load of now, so
// there are gaps while this program was closed: the line stops there, and gaps lists them as [from, to].
function prepareCurve(readings, nowMs) {
  const start = nowMs - 24 * ONE_HOUR_MS;
  const valid = readings
    .map((r) => ({ time: r.time, timeMs: new Date(r.time).getTime(), load_gw: r.load_gw }))
    .filter((r) => r.timeMs >= start && finite(r.load_gw))
    .sort((a, b) => a.timeMs - b.timeMs);
  const end = Math.max(nowMs, valid.at(-1)?.timeMs ?? nowMs);

  const points = [];
  const gaps = [];
  let from = start;
  for (const row of valid) {
    if (row.timeMs - from > ONE_HOUR_MS) {
      gaps.push([from, row.timeMs]);
      points.push({ time: null, timeMs: from + 1, load_gw: null });
    }
    points.push(row);
    from = row.timeMs;
  }
  if (end - from > ONE_HOUR_MS) gaps.push([from, end]);
  return { points, gaps, domain: [start, end] };
}

// A reading between two gaps has no line, only a dot.
function LonelyDot({ cx, cy, index, points, stroke }) {
  if (cy == null || points[index - 1]?.y != null || points[index + 1]?.y != null) return null;
  return <circle cx={cx} cy={cy} r={2.5} fill={stroke} />;
}

function prepareDailyData(daily) {
  if (!daily || !daily.length) return [];
  const out = [];
  let prevMonth = '';
  let prevMs = null;

  for (const row of daily) {
    if (!row?.date || !finite(row.peak_gw)) continue;
    const ms = Date.parse(`${row.date}T00:00:00Z`);
    if (prevMs !== null && Number.isFinite(ms) && ms - prevMs > 3 * 24 * ONE_HOUR_MS) {
      out.push({
        date: `${row.date}-gap`,
        peak_gw: null,
        reserve_rate: null,
        tick: '',
      });
    }
    const ym = row.date.slice(0, 7);
    let tick = '';
    if (ym !== prevMonth) {
      // No label for the last days of a month at the left edge: it would cover the next one.
      if (Number(row.date.slice(8, 10)) <= 7) tick = `${Number(row.date.slice(5, 7))}月`;
      prevMonth = ym;
    }
    out.push({
      date: row.date,
      peak_gw: row.peak_gw,
      reserve_rate: finite(row.reserve_rate) ? row.reserve_rate : null,
      tick,
    });
    if (Number.isFinite(ms)) prevMs = ms;
  }
  return out;
}

function CurveTooltip({ active, payload }) {
  if (!active || !payload || !payload.length) return null;
  const row = payload[0].payload;
  if (!row || row.load_gw == null || !row.time) return null;
  return (
    <div className="chart-tooltip">
      <p>{formatTwMonthDayClock(row.time)}（台灣時間）</p>
      <p>用電：{row.load_gw.toFixed(2)} GW</p>
    </div>
  );
}

function DailyTooltip({ active, payload }) {
  if (!active || !payload || !payload.length) return null;
  const row = payload[0].payload;
  if (!row || row.peak_gw == null) return null;
  return (
    <div className="chart-tooltip">
      <p>{row.date.replace(/-/g, '/')}</p>
      <p>尖峰：{row.peak_gw.toFixed(1)} GW</p>
      {finite(row.reserve_rate) && <p>備轉容量率：{row.reserve_rate.toFixed(1)}%</p>}
    </div>
  );
}

export default function TaiwanView({ data, loading, error, retry, nowMs }) {
  const colors = useChartColors();

  if (loading && !data) {
    return <p className="page-message">載入中...</p>;
  }

  if (error && !data) {
    return (
      <div className="page-message" role="alert">
        <p>無法連線至伺服器。</p>
        <button type="button" className="look-button is-primary" onClick={retry}>重試</button>
      </div>
    );
  }

  if (data?.refresh_in_progress && !data?.latest && !data?.forecast && !(data?.problems?.length)) {
    return <p className="page-message">正在更新台電資料...</p>;
  }

  const latest = data?.latest || null;
  const forecast = data?.forecast || null;
  const yesterday = data?.yesterday || null;
  // The sun comes back in the morning; a kind that Taiwan no longer uses needs no row.
  const groups = (latest?.groups || []).filter((item) => item.gw > 0 || item.key === 'solar');
  const readings24h = data?.readings_24h || [];
  const dailyHistory = data?.daily_history || [];
  const problems = data?.problems || [];

  const loadNow = finite(latest?.load_gw) ? latest.load_gw : null;
  const peakForecast = finite(forecast?.peak_gw) ? forecast.peak_gw : null;
  const reserveRate = finite(forecast?.reserve_rate) ? forecast.reserve_rate : null;
  const band = reserveBand(reserveRate);

  // Taipower only tells the load of now, so the curve grows while this is open.
  const hasCurve = readings24h.length >= 6;
  const curve = prepareCurve(readings24h, nowMs);
  const dailyData = prepareDailyData(dailyHistory);
  const dailyTickMap = new Map(dailyData.map((d) => [d.date, d.tick]));
  const dailyTicks = dailyData.filter((d) => d.tick).map((d) => d.date);
  const compSentence = monthComparisonSentence(data?.month_comparison);

  // The mix and the demand come from two files; one of them can stand still.
  const generationIsOld = latest?.generation_time
    && nowMs - new Date(latest.generation_time).getTime() > 60 * 60 * 1000;

  const reserveNote = finite(forecast?.reserve_gw)
    ? `備轉容量 ${forecast.reserve_gw.toFixed(1)} GW`
    : '台電今日預測';

  return (
    <>
      {(problems.length > 0 || error) && (
        <div className="notice" role="status">
          {error && <span>無法更新資料，目前顯示上次紀錄。</span>}
          {problems.map((msg) => (
            <span key={msg}>{msg}</span>
          ))}
        </div>
      )}

      <section className="tiles">
        <article className="look-card tile">
          <h2>現在用電</h2>
          <p className="look-number">{loadNow != null ? `${loadNow.toFixed(1)} GW` : DASH}</p>
          <p className="tile-note">
            {loadNow != null && peakForecast ? `今天尖峰的 ${Math.round((loadNow / peakForecast) * 100)}%` : DASH}
          </p>
        </article>

        <article className="look-card tile">
          <h2>今天尖峰</h2>
          <p className="look-number">{peakForecast != null ? `${peakForecast.toFixed(1)} GW` : DASH}</p>
          <p className="tile-note">{peakComparisonNote(forecast, yesterday)}</p>
        </article>

        <article className="look-card tile">
          <h2>備轉容量率</h2>
          <div className="tile-value-row">
            <p className="look-number">{reserveRate != null ? `${reserveRate.toFixed(1)}%` : DASH}</p>
            {band && (
              <span className={`reserve-badge ${band.tone}`}>{band.label}</span>
            )}
          </div>
          <p className="tile-note">{reserveNote}</p>
        </article>
      </section>

      <section className="tw-main">
        <article className="look-card tw-card">
          <div className="tw-card-header">
            <h2>發電結構</h2>
            {finite(latest?.total_generation_gw) && (
              <span className="tw-card-sub">
                {generationIsOld ? `${formatTwMonthDayClock(latest.generation_time)} 的資料・` : ''}
                合計 {latest.total_generation_gw.toFixed(1)} GW
              </span>
            )}
          </div>

          {groups.length === 0 ? (
            <div className="chart-empty">尚無各機組發電資料。</div>
          ) : (
            <div className="tw-bars" role="list" aria-label="各能源發電量">
              {groups.map((item) => {
                const color = GROUP_COLORS[item.key] || GROUP_COLORS.other;
                const widthPct = Math.min(100, Math.max(0, finite(item.share) ? item.share : 0));
                return (
                  <div className="tw-bar-row" role="listitem" key={item.key}>
                    <span className="tw-bar-label">
                      <span className="tw-swatch" style={{ background: color }} aria-hidden="true" />
                      {item.label}
                    </span>
                    <div className="tw-bar-track" aria-hidden="true">
                      <div
                        className="tw-bar-fill"
                        style={{
                          width: `${widthPct}%`,
                          minWidth: item.gw > 0 ? '2px' : '0',
                          background: color,
                        }}
                      />
                    </div>
                    <span className="tw-bar-values">
                      <span className="tw-bar-gw">{item.gw.toFixed(2)} GW</span>
                      <span className="tw-bar-share">{item.share.toFixed(1)}%</span>
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </article>

        <div className="tw-right">
          {hasCurve && <article className="look-card tw-card tw-card-chart">
            <div className="tw-card-header">
              <h2>過去 24 小時用電</h2>
              <span className="tw-card-sub">GW・台灣時間</span>
            </div>
            <div className="tw-chart-body">
              <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={curve.points} margin={{ top: 8, right: 20, left: 0, bottom: 2 }}>
                    <CartesianGrid stroke={colors.line} vertical={false} />
                    <XAxis
                      dataKey="timeMs"
                      type="number"
                      domain={curve.domain}
                      ticks={twHourTicks(...curve.domain, 3)}
                      interval={0}
                      tickFormatter={(ms) => formatTwClock(ms)}
                      stroke={colors.quiet}
                      tick={{ fill: colors.quiet, fontSize: 12 }}
                      axisLine={false}
                    />
                    <YAxis
                      stroke={colors.quiet}
                      tick={{ fill: colors.quiet, fontSize: 12 }}
                      axisLine={false}
                      tickLine={false}
                      width={42}
                      domain={['auto', 'auto']}
                      tickCount={4}
                      allowDecimals={false}
                      interval={0}
                    />
                    {curve.gaps.map(([from, to]) => (
                      <ReferenceArea
                        key={from}
                        x1={from}
                        x2={to}
                        fill={colors.soft}
                        fillOpacity={0.5}
                        label={to - from > 3 * ONE_HOUR_MS ? { value: '沒有資料', fill: colors.quiet, fontSize: 12 } : undefined}
                      />
                    ))}
                    <Tooltip content={<CurveTooltip />} />
                    <Line
                      type="monotone"
                      dataKey="load_gw"
                      stroke={colors.measured}
                      strokeWidth={2}
                      dot={<LonelyDot />}
                      activeDot={{ r: 4, fill: colors.measured, strokeWidth: 0 }}
                      connectNulls={false}
                      isAnimationActive={false}
                    />
                  </LineChart>
              </ResponsiveContainer>
            </div>
          </article>}

          <article className="look-card tw-card tw-card-history">
            <div className="tw-card-header">
              <h2>過去 12 個月每日尖峰</h2>
              <span className="tw-card-sub">GW</span>
            </div>
            <div className="tw-chart-body">
              {dailyData.length === 0 ? (
                <div className="chart-empty" role="status">
                  <p>{data?.refresh_in_progress ? '正在讀取…' : '尚無每日尖峰紀錄。'}</p>
                </div>
              ) : (
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={dailyData} margin={{ top: 8, right: 16, left: 0, bottom: 2 }}>
                    <CartesianGrid stroke={colors.line} vertical={false} />
                    <XAxis
                      dataKey="date"
                      ticks={dailyTicks}
                      tickFormatter={(d) => dailyTickMap.get(d) || ''}
                      stroke={colors.quiet}
                      tick={{ fill: colors.quiet, fontSize: 12 }}
                      interval={0}
                      axisLine={false}
                    />
                    <YAxis
                      stroke={colors.quiet}
                      tick={{ fill: colors.quiet, fontSize: 12 }}
                      axisLine={false}
                      tickLine={false}
                      width={42}
                      domain={['auto', 'auto']}
                      tickCount={4}
                      allowDecimals={false}
                      interval={0}
                    />
                    <Tooltip content={<DailyTooltip />} />
                    <Line
                      type="monotone"
                      dataKey="peak_gw"
                      stroke={colors.measured}
                      strokeWidth={1.75}
                      dot={false}
                      activeDot={{ r: 4, fill: colors.measured, strokeWidth: 0 }}
                      connectNulls={false}
                      isAnimationActive={false}
                    />
                  </LineChart>
                </ResponsiveContainer>
              )}
            </div>
            {compSentence && <p className="tw-comparison">{compSentence}</p>}
          </article>
        </div>
      </section>

      <footer className="tw-footer">
        <span>資料：台灣電力公司</span>
        {!hasCurve && <span>24 小時用電圖：開著一個多小時後出現</span>}
      </footer>
    </>
  );
}
