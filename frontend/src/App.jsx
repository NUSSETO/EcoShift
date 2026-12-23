import { useEffect, useRef, useState } from 'react';
import { useData } from './api/useData';
import { useTaiwanData } from './api/useTaiwanData';
import Controls from './components/Controls';
import OverlayChart from './components/OverlayChart';
import TaiwanView from './components/TaiwanView';
import { taiwanDataStatus } from './taiwanTime';
import './index.css';

const UK = 'Europe/London';
const DASH = '\u2013';

function finite(value) {
  return typeof value === 'number' && Number.isFinite(value);
}

function ukHourMinute(iso) {
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: UK,
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    hourCycle: 'h23',
  }).format(new Date(iso));
}

function ukDateKey(iso) {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: UK,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date(iso));
}

function formatAge(ms) {
  const minutes = Math.max(0, Math.round(ms / 60000));
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours === 1 ? '1 hour ago' : `${hours} hours ago`;
}

function latestActual(timeseries) {
  if (!timeseries) return null;
  for (let i = timeseries.length - 1; i >= 0; i--) {
    const row = timeseries[i];
    if (finite(row.energy_draw?.actual) || finite(row.carbon_emissions?.actual)) return row;
  }
  return null;
}

function findByTime(timeseries, iso) {
  return timeseries.find((row) => row.timestamp === iso) || null;
}

function demandNote(nowGw, yesterdayGw) {
  if (!finite(nowGw) || !finite(yesterdayGw)) return '';
  const diff = nowGw - yesterdayGw;
  if (Math.abs(diff) < 0.05) return 'same as yesterday at this hour';
  const amount = Math.abs(diff).toFixed(1);
  return diff > 0
    ? `${amount} GW more than yesterday at this hour`
    : `${amount} GW less than yesterday at this hour`;
}

function co2Band(grams) {
  if (!finite(grams)) return '';
  if (grams < 100) return 'low (under 100)';
  if (grams <= 200) return 'medium (100 to 200)';
  return 'high (over 200)';
}

function nextPeak(timeseries, latestTs) {
  if (!timeseries || !latestTs) return null;
  let best = null;
  for (const row of timeseries) {
    if (row.timestamp <= latestTs) continue;
    const value = row.energy_draw?.predicted;
    if (!finite(value)) continue;
    if (!best || value > best.value) best = { value, timestamp: row.timestamp };
  }
  return best;
}

function peakWhen(peakTs, nowMs) {
  const day = ukDateKey(peakTs) === ukDateKey(nowMs) ? 'today' : 'tomorrow';
  return `forecast for ${day} ${ukHourMinute(peakTs)} UK time`;
}

// Hours up to the last reading for which the source has no value.
function missingHours(timeseries, metric) {
  const last = timeseries.findLastIndex((row) => finite(row[metric]?.actual));
  return timeseries.slice(0, last).filter((row) => !finite(row[metric]?.actual)).length;
}

function dataStatus(latestTs, nowMs) {
  if (!latestTs) return { text: '', stale: false };
  const start = new Date(latestTs).getTime();
  const end = start + 60 * 60 * 1000;
  const ageMs = nowMs - end;
  const from = ukHourMinute(latestTs);
  const to = ukHourMinute(new Date(end).toISOString());
  const hoursOld = ageMs / 3600000;
  if (hoursOld > 3) {
    const hours = Math.max(1, Math.round(hoursOld));
    return { text: `Data is ${hours} hours old`, stale: true };
  }
  return {
    text: `Data up to ${from}-${to} UK time, ${formatAge(ageMs)}`,
    stale: false,
  };
}

function tonnes(value) {
  return Math.round(value).toLocaleString('en-GB');
}

function accuracyLine(accuracy, metric) {
  const block = metric === 'energy_draw' ? accuracy?.energy : accuracy?.carbon;
  if (!block || !finite(block.mae) || !finite(block.baseline_mae)) return null;
  const days = finite(accuracy?.backtest_days) ? accuracy.backtest_days : 14;
  if (metric === 'energy_draw') {
    return `On average the forecast is off by ${block.mae.toFixed(1)} GW (last ${days} days). Repeating yesterday would be off by ${block.baseline_mae.toFixed(1)} GW.`;
  }
  return `On average the forecast is off by ${tonnes(block.mae)} tonnes per hour (last ${days} days). Repeating yesterday would be off by ${tonnes(block.baseline_mae)}.`;
}

function RegionSwitch({ region, setRegion }) {
  return (
    <div className="region-switch" role="group" aria-label="地區切換">
      <button
        type="button"
        aria-pressed={region === 'TW'}
        onClick={() => setRegion('TW')}
      >
        台灣
      </button>
      <span className="region-divider" aria-hidden="true" />
      <button
        type="button"
        aria-pressed={region === 'GB'}
        onClick={() => setRegion('GB')}
      >
        英國
      </button>
    </div>
  );
}

function DownloadMenu({ timeRange, disabled }) {
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => {
      if (event.key === 'Escape') setOpen(false);
    };
    const onClick = (event) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target)) setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onClick);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onClick);
    };
  }, [open]);

  const summaryRange = timeRange === 'MTD' ? 'MTD' : '7D';

  async function download(type, range) {
    setOpen(false);
    setFailed(false);
    try {
      const baseUrl = import.meta.env.VITE_API_URL ?? 'http://localhost:8000';
      const params = new URLSearchParams({ type });
      if (type !== 'forecast') params.set('range', range);
      const res = await fetch(`${baseUrl}/api/v1/metrics/report?${params}`);
      if (!res.ok) throw new Error('download failed');
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      const match = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '');
      link.href = url;
      link.download = match ? match[1] : 'EcoShift.csv';
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch {
      setFailed(true);
    }
  }

  return (
    <div className="download" ref={wrapRef}>
      <button
        type="button"
        className="download-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
      >
        Download CSV
      </button>
      {open && (
        <div className="download-menu" role="menu">
          <button type="button" role="menuitem" onClick={() => download('timeseries', timeRange)}>
            This chart
          </button>
          <button type="button" role="menuitem" onClick={() => download('summary', summaryRange)}>
            Daily summary
          </button>
          <button type="button" role="menuitem" onClick={() => download('forecast', timeRange)}>
            Forecast
          </button>
        </div>
      )}
      {failed && <span className="download-fail">Download failed</span>}
    </div>
  );
}

export default function App() {
  const [region, setRegion] = useState('TW');
  const [timeRange, setTimeRange] = useState('24H');
  const [metric, setMetric] = useState('energy_draw');
  const tw = useTaiwanData(region === 'TW');
  const gb = useData(timeRange, region === 'GB');
  const [nowMs, setNowMs] = useState(Date.now);

  useEffect(() => {
    const timer = setInterval(() => setNowMs(Date.now()), 30000);
    return () => clearInterval(timer);
  }, []);

  if (region === 'TW') {
    const twReadingTime = tw.data?.latest?.time || tw.data?.forecast?.publish_time || null;
    const twStatus = taiwanDataStatus(twReadingTime, nowMs);

    return (
      <div className="app">
        <header className="header">
          <div className="brand">
            <h1>EcoShift</h1>
            <RegionSwitch region={region} setRegion={setRegion} />
            <p>台灣即時用電與發電結構</p>
          </div>
          <div className="header-right">
            {twStatus.text && (
              <span className={`data-age ${twStatus.stale ? 'stale' : 'fresh'}`}>
                <span className="dot" aria-hidden="true" />
                {twStatus.text}
              </span>
            )}
          </div>
        </header>

        <TaiwanView
          data={tw.data}
          loading={tw.loading}
          error={tw.error}
          retry={tw.retry}
          nowMs={nowMs}
        />
      </div>
    );
  }

  const { data, dataRange, loading, error, retry } = gb;
  const timeseries = data?.timeseries || [];
  const latest = latestActual(timeseries);
  const latestTs = latest?.timestamp || data?.metadata?.latest_actual || null;
  const status = dataStatus(latestTs, nowMs);

  const demandNow = latest && finite(latest.energy_draw?.actual) ? latest.energy_draw.actual : null;
  const yesterdayTs = latestTs
    ? new Date(new Date(latestTs).getTime() - 24 * 60 * 60 * 1000).toISOString().replace('.000Z', 'Z')
    : null;
  const yesterdayRow = yesterdayTs ? findByTime(timeseries, yesterdayTs) : null;
  const yesterdayDemand = yesterdayRow && finite(yesterdayRow.energy_draw?.actual)
    ? yesterdayRow.energy_draw.actual
    : null;

  const carbonNow = latest && finite(latest.carbon_emissions?.actual) ? latest.carbon_emissions.actual : null;
  const intensity = finite(demandNow) && demandNow > 0 && finite(carbonNow)
    ? (carbonNow / demandNow)
    : null;

  const peak = nextPeak(timeseries, latestTs);
  const missing = missingHours(timeseries, metric);
  const line = accuracyLine(data?.metadata?.forecast_accuracy, metric);

  let headerNote = '';
  if (error && data) {
    headerNote = dataRange && dataRange !== timeRange
      ? 'Could not load this range. Showing the last data.'
      : 'Could not refresh. Showing the last data.';
  }

  return (
    <div className="app">
      <header className="header">
        <div className="brand">
          <h1>EcoShift</h1>
          <RegionSwitch region={region} setRegion={setRegion} />
          <p>Great Britain&apos;s electricity demand and CO2</p>
        </div>
        <div className="header-right">
          {headerNote && <span className="header-note">{headerNote}</span>}
          {status.text && (
            <span className={`data-age ${status.stale ? 'stale' : 'fresh'}`}>
              <span className="dot" aria-hidden="true" />
              {status.text}
            </span>
          )}
          <DownloadMenu timeRange={timeRange} disabled={!data} />
        </div>
      </header>

      {loading && !data ? (
        <p className="page-message">Loading...</p>
      ) : error && !data ? (
        <div className="page-message" role="alert">
          <p>Could not reach the server.</p>
          <button type="button" onClick={retry}>Try again</button>
        </div>
      ) : (
        <>
          <section className="tiles">
            <article className="tile">
              <h2>Demand now</h2>
              <p className="tile-value">{finite(demandNow) ? `${demandNow.toFixed(1)} GW` : DASH}</p>
              <p className="tile-note">{demandNote(demandNow, yesterdayDemand) || DASH}</p>
            </article>
            <article className="tile">
              <h2>CO2 per kWh now</h2>
              <p className="tile-value">{finite(intensity) ? `${Math.round(intensity)} g` : DASH}</p>
              <p className="tile-note">{co2Band(intensity) || DASH}</p>
            </article>
            <article className="tile">
              <h2>Next peak</h2>
              <p className="tile-value">{peak ? `${peak.value.toFixed(1)} GW` : DASH}</p>
              <p className="tile-note">{peak ? peakWhen(peak.timestamp, nowMs) : DASH}</p>
            </article>
          </section>

          <Controls
            timeRange={timeRange}
            setTimeRange={setTimeRange}
            metric={metric}
            setMetric={setMetric}
          />

          <div className="chart-panel">
            <OverlayChart data={timeseries} metric={metric} timeRange={timeRange} />
          </div>

          <p className="accuracy">
            {line}
            {missing > 0 && ` The source has no ${metric === 'energy_draw' ? 'demand' : 'CO2'} data for ${missing} of the hours shown.`}
          </p>

          <details className="sources">
            <summary>Where the numbers come from</summary>
            <ul>
              <li>Demand: Elexon for the last day, every half hour; NESO before that.</li>
              <li>CO2 per kWh: Carbon Intensity API.</li>
              <li>Tonnes per hour = demand in GW times CO2 per kWh.</li>
              <li>The forecast is the method with the smallest recent error: a trained model, same hour yesterday, or same hour last week.</li>
            </ul>
          </details>
        </>
      )}
    </div>
  );
}
