import { useState, lazy, Suspense } from 'react';
import { useData } from './api/useData';
import { useSettings, toBaseUnit } from './context/useSettings';
import AlertPanel from './components/AlertPanel';
import Controls from './components/Controls';
import OverlayChart from './components/OverlayChart';
import SettingsModal from './components/SettingsModal';
// Secondary tabs are loaded on demand to keep the initial bundle small
const Reports = lazy(() => import('./components/Reports'));
const About = lazy(() => import('./components/About'));
import SkeletonDashboard from './components/SkeletonDashboard';
import { Loader2 } from 'lucide-react';
import './index.css';

/**
 * Root layout and state manager for the EcoShift dashboard.
 *
 * Responsibilities:
 *   - Fetches timeseries data via useData hook (auto-refreshes every 60s).
 *   - Evaluates threshold alerts **client-side** (instant reaction to Settings
 *     changes, no network round-trip). The 24H scan window is anchored to the
 *     latest actual data timestamp — not Date.now() — because NESO data lags
 *     24-28 hours behind real time.
 *   - Manages tab routing: Dashboard | Reports | About (+ Settings modal).
 *   - Renders the 3-column header grid: Logo | Alert cards | Live status.
 */
function App() {
  const [activeTab, setActiveTab] = useState('dashboard');
  const [timeRange, setTimeRange] = useState('24H');
  const [metric, setMetric] = useState('energy_draw');
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const { settings } = useSettings();
  
  // Pass timeRange to hook
  const { data, dataRange, loading, isRefreshing, error, lastUpdated, retry } = useData(timeRange);
  // True while a request is in flight but older data is still on screen
  // (switching range, or a manual retry); the skeleton covers the no-data case
  const isReloadingWithData = loading && data != null;

  // ── Alert evaluation ──────────────────────────────────────────────────────
  // Alerts are computed entirely client-side from user-configured thresholds
  // so they react instantly to Settings changes without a network round-trip.
  // We evaluate the most recent 24H of available actual data.
  // NOTE: NESO data can lag 24-28h behind real-time, so we anchor the 24H
  // window to the LATEST actual timestamp in the dataset — not Date.now().
  //
  // IMPORTANT: API data is always in base units (kWh / kgCO2). When the user
  // selects 'large' display units, thresholds in Settings are stored in MWh /
  // Tonnes. We convert thresholds back to base units here for comparison.
  const energyThresholdBase = toBaseUnit(settings.thresholds.energy_draw, settings.unitPreference);
  const carbonThresholdBase = toBaseUnit(settings.thresholds.carbon_emissions, settings.unitPreference);
  const currentThresholdBase = metric === 'energy_draw' ? energyThresholdBase : carbonThresholdBase;

  let isExceeded = false;
  const activeAlerts = [];
  let firstActualMs = 0;
  let latestActualMs = 0;
  let forecastEndMs = 0;

  if (data?.timeseries && data.timeseries.length > 0) {
    // Find the first and most recent actual data point timestamps in the dataset
    for (const item of data.timeseries) {
      const t = new Date(item.timestamp).getTime();
      if (!Number.isFinite(t)) continue;
      const hasActual = item.energy_draw?.actual != null || item.carbon_emissions?.actual != null;
      const hasPred = item.energy_draw?.predicted != null || item.carbon_emissions?.predicted != null;
      if (hasActual) {
        if (firstActualMs === 0 || t < firstActualMs) firstActualMs = t;
        if (t > latestActualMs) latestActualMs = t;
      }
      if (hasPred && t > forecastEndMs) {
        forecastEndMs = t;
      }
    }

    if (latestActualMs === 0 && data.metadata?.latest_actual) {
      const metaLatest = new Date(data.metadata.latest_actual).getTime();
      if (Number.isFinite(metaLatest)) latestActualMs = metaLatest;
    }

    // 24H window anchored to the latest actual (not wall-clock time)
    const cutoff24H = latestActualMs - 24 * 60 * 60 * 1000;

    // Actuals within the last 24H of available data
    const recent24H = latestActualMs > 0
      ? data.timeseries.filter(item => {
          const ts = new Date(item.timestamp).getTime();
          return ts >= cutoff24H && ts <= latestActualMs && (
            item.energy_draw?.actual != null ||
            item.carbon_emissions?.actual != null
          );
        })
      : [];

    // Latest actual for chart-glow calculation
    const latestActual = [...data.timeseries]
      .reverse()
      .find(item => item[metric]?.actual != null);
    if (latestActual && latestActual[metric].actual > currentThresholdBase) {
      isExceeded = true;
    }

    // Helper: format a base-unit value for the user's display preference.
    // Use 3 decimal places in large mode (1 kWh / 1 kgCO2 precision) so small
    // values never round to equal the threshold in alert messages.
    const formatValue = (val) => {
      if (settings.unitPreference === 'large') return (val / 1000).toFixed(3);
      return Number(val).toFixed(1);
    };

    // Energy threshold — find most recent breach in last 24H
    const energyBreach = [...recent24H]
      .reverse()
      .find(item => item.energy_draw?.actual != null && item.energy_draw.actual > energyThresholdBase);
    if (energyBreach) {
      const unit = settings.unitPreference === 'large' ? 'MWh' : 'kWh';
      activeAlerts.push({
        alert_id: `energy_draw_exceed_${energyBreach.timestamp}`,
        type: 'PEAK_GRID_DRAW',
        message: `Energy draw of ${formatValue(energyBreach.energy_draw.actual)} ${unit} exceeded the ${formatValue(energyThresholdBase)} ${unit} threshold.`,
        timestamp: energyBreach.timestamp,
        severity: 'CRITICAL',
      });
    }

    // Carbon threshold — find most recent breach in last 24H
    const carbonBreach = [...recent24H]
      .reverse()
      .find(item => item.carbon_emissions?.actual != null && item.carbon_emissions.actual > carbonThresholdBase);
    if (carbonBreach) {
      const unit = settings.unitPreference === 'large' ? 'Tonnes CO₂' : 'kgCO₂';
      activeAlerts.push({
        alert_id: `carbon_emissions_exceed_${carbonBreach.timestamp}`,
        type: 'HIGH_CARBON_EMISSIONS',
        message: `Carbon emissions of ${formatValue(carbonBreach.carbon_emissions.actual)} ${unit} exceeded the ${formatValue(carbonThresholdBase)} ${unit} threshold.`,
        timestamp: carbonBreach.timestamp,
        severity: 'CRITICAL',
      });
    }
  }

  // NESO data normally lags 24-28h behind wall-clock time. Flag data as historical/stale
  // if the latest observation is older than 36h or the 24h forecast window has already elapsed.
  // Use lastUpdated (state updated on each poll) to keep render pure for React 19 hooks rules.
  const referenceNowMs = lastUpdated ? lastUpdated.getTime() : 0;
  const isForecastInPast = referenceNowMs > 0 && forecastEndMs > 0 && forecastEndMs < referenceNowMs;
  const isStaleData = referenceNowMs > 0 && latestActualMs > 0 && (
    (referenceNowMs - latestActualMs) > 36 * 60 * 60 * 1000 || isForecastInPast
  );

  const formatTimestampShort = (ms) => {
    const dt = new Date(ms);
    return dt.toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' })
      + ' '
      + dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZoneName: 'short' });
  };

  const accuracy = data?.metadata?.forecast_accuracy;
  const metricAccuracy = metric === 'energy_draw' ? accuracy?.energy : accuracy?.carbon;
  let forecastAccuracyLine = null;
  if (
    metricAccuracy
    && Number.isFinite(metricAccuracy.mae)
    && Number.isFinite(metricAccuracy.baseline_mae)
  ) {
    const isLarge = settings.unitPreference === 'large';
    const unit = metric === 'energy_draw'
      ? (isLarge ? 'MWh' : 'kWh')
      : (isLarge ? 'Tonnes CO₂' : 'kgCO₂');
    const formatMae = (value) => {
      const shown = isLarge ? value / 1000 : value;
      return isLarge ? shown.toFixed(3) : String(Math.round(shown));
    };
    const days = Number.isFinite(accuracy?.backtest_days) ? accuracy.backtest_days : null;
    const windowText = days ? `the last ${days} days` : 'the recent backtest';
    forecastAccuracyLine = `Typical error over ${windowText}: ${formatMae(metricAccuracy.mae)} ${unit} (same hour yesterday: ${formatMae(metricAccuracy.baseline_mae)} ${unit})`;
  }

  // Before the first response there is nothing live to claim yet
  const statusMode = (isRefreshing || !data)
    ? 'refreshing'
    : (error && data)
      ? 'error'
      : isStaleData
        ? 'stale'
        : 'live';

  const statusLabel = statusMode === 'refreshing'
    ? (data ? 'Refreshing...' : 'Connecting...')
    : statusMode === 'error'
      ? 'Connection Error'
      : statusMode === 'stale'
        ? 'Historical Data'
        : 'Live Integration';

  // Only block the whole screen if we have nothing to show. When a background
  // refresh fails we keep the last good data and show a warning in the header.
  if (error && !data) {
    return (
      <div className="error-screen" role="alert">
        <h2>Failed to Load Data</h2>
        <p>{error}</p>
        <p>The server may still be starting. Trying again automatically.</p>
        <button type="button" className="retry-btn" onClick={retry}>Retry</button>
      </div>
    );
  }

  return (
    <div className="app-container">
      {/* Top Bar Navigation — Logo | Alerts (center) | Status */}
      <header className="dashboard-header">
        <div className="header-brand">
          <h2>EcoShift</h2>
          <p className="brand-subtitle">Energy &amp; Emissions Tracker</p>
        </div>
        <div className="header-alerts-slot">
          <AlertPanel alerts={activeAlerts} mode="header" />
        </div>
        <div className="header-status-group">
          {error && data && (
            <span className="stale-data-warning" role="status" title={error}>
              {dataRange !== timeRange
                ? `Could not load ${timeRange}, showing ${dataRange}`
                : 'Refresh failed, showing last data'}
              <button type="button" className="retry-btn retry-btn-inline" onClick={retry}>Retry</button>
            </span>
          )}
          {lastUpdated && (
            <span className="last-checked-label">
              Checked: {lastUpdated.toLocaleTimeString()}
            </span>
          )}
          <div className={`status-indicator status-${statusMode}`}>
            <span
              className={statusMode === 'refreshing' ? 'spinner-small status-spinner' : 'pulse-dot'}
              aria-hidden="true"
            ></span>
            <span>{statusLabel}</span>
          </div>
        </div>
      </header>

      <div className="app-content-layout">
        {/* Sidebar Navigation */}
        <nav className="sidebar" aria-label="Main navigation">
          <ul className="nav-links">
            <li className={activeTab === 'dashboard' ? 'active' : ''}>
              <a
                href="#"
                aria-current={activeTab === 'dashboard' ? 'page' : undefined}
                onClick={(e) => { e.preventDefault(); setActiveTab('dashboard'); }}
              >
                Dashboard
              </a>
            </li>
            <li className={activeTab === 'reports' ? 'active' : ''}>
              <a
                href="#"
                aria-current={activeTab === 'reports' ? 'page' : undefined}
                onClick={(e) => { e.preventDefault(); setActiveTab('reports'); }}
              >
                Reports
              </a>
            </li>
          </ul>
          <div className="sidebar-bottom">
            <ul className="nav-links">
              <li className={activeTab === 'about' ? 'active' : ''}>
                <a
                  href="#"
                  aria-current={activeTab === 'about' ? 'page' : undefined}
                  onClick={(e) => { e.preventDefault(); setActiveTab('about'); }}
                >
                  About
                </a>
              </li>
              <li>
                <a
                  href="#"
                  aria-haspopup="dialog"
                  onClick={(e) => { e.preventDefault(); setIsSettingsOpen(true); }}
                >
                  Settings
                </a>
              </li>
            </ul>
          </div>
        </nav>

        <div className="main-wrapper">
          {loading && !data ? (
            <SkeletonDashboard />
          ) : (
            <main className="dashboard-container">
              {activeTab === 'dashboard' ? (
                <>
                  <section className="controls-section">
                    <Controls
                      timeRange={timeRange}
                      setTimeRange={setTimeRange}
                      metric={metric}
                      setMetric={setMetric}
                    />
                  </section>

                  <section className="charts-grid">
                    <div className={`chart-container glass-panel ${isExceeded ? 'critical-glow' : ''}`}>
                      <div className="chart-header-row">
                        <div className="chart-header">
                          <h2>
                            {metric === 'energy_draw' ? 'Energy Draw' : 'Carbon Emissions'}{' '}
                            {settings.unitPreference === 'large'
                              ? (metric === 'energy_draw' ? '(MWh)' : '(Tonnes CO₂)')
                              : (metric === 'energy_draw' ? '(kWh)' : '(kgCO₂)')}
                          </h2>
                          <button
                            type="button"
                            className="info-tooltip"
                            aria-label="Chart help: Solid lines show observed actuals. Dashed lines show the 24-hour forecast from the latest observation. Hover any point for exact values."
                            data-tip="Solid lines show observed actuals. Dashed lines show the 24-hour forecast from the latest observation. Hover any point for exact values."
                          >
                            ?
                          </button>
                        </div>
                        {firstActualMs > 0 && latestActualMs > 0 && (
                          <p className="chart-coverage-note">
                            Observed: {formatTimestampShort(firstActualMs)} – {formatTimestampShort(latestActualMs)}
                            {forecastEndMs > latestActualMs ? ' · +24h forecast' : ''}
                          </p>
                        )}
                        {forecastAccuracyLine && (
                          <p className="chart-coverage-note">{forecastAccuracyLine}</p>
                        )}
                      </div>

                      {isStaleData && (
                        <div className="stale-forecast-banner" role="status">
                          Historical snapshot: latest observation is from {formatTimestampShort(latestActualMs)}.
                          {data?.metadata?.data_refresh_in_progress
                            ? ' Updating to the latest data...'
                            : isForecastInPast
                              ? ' The 24-hour forecast window has already elapsed and does not represent current grid conditions.'
                              : ' Data is older than the typical 24–28h NESO delay.'}
                        </div>
                      )}
                      
                      {/* Wrapping chart to overlay local loader */}
                      <div className="chart-relative-wrapper">
                          {(isRefreshing || isReloadingWithData) && (
                              <div className="chart-loading-overlay">
                                  <Loader2 className="spinner" size={48} aria-label="Loading chart data" />
                              </div>
                          )}
                          <OverlayChart data={data?.timeseries} metric={metric} />
                      </div>

                      <div className="ml-disclaimer">
                        Note: The 24-hour forecast is an estimate from recent history and should be used for guidance only. Actual energy draw and carbon emissions may vary.
                      </div>
                    </div>
                  </section>
                </>
              ) : (
                <Suspense fallback={<div className="tab-loading"><Loader2 className="spinner" size={32} /></div>}>
                  {activeTab === 'reports' ? <Reports /> : activeTab === 'about' ? <About /> : null}
                </Suspense>
              )}

              <SettingsModal
                isOpen={isSettingsOpen}
                onClose={() => setIsSettingsOpen(false)}
              />

              {(activeTab === 'reports' || activeTab === 'about') && (
                <footer className="dashboard-footer">
                  <p>Data powered by NESO Demand &amp; Carbon Intensity APIs. ML forecasts are estimates only.</p>
                </footer>
              )}
            </main>
          )}
        </div>
      </div>
    </div>
  );
}

export default App;
