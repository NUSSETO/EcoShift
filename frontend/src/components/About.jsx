import { Globe, Database, Cpu, BarChart3 } from 'lucide-react';

const DATA_SOURCES = [
  {
    icon: Globe,
    name: 'NESO National Grid',
    detail: 'UK national electricity demand — half-hourly actual readings (resource 177f6fa4). Data typically lags 24–28 hours behind real-time.',
    url: 'https://data.nationalgrideso.com/',
  },
  {
    icon: BarChart3,
    name: 'Carbon Intensity API',
    detail: 'UK government public API providing national and regional carbon emission intensity of the electricity grid, measured in gCO₂ per kWh.',
    url: 'https://carbonintensity.org.uk/',
  },
];

export default function About() {
  return (
    <div className="about-container">
      <div className="about-page-header">
        <h2 className="about-page-title">About EcoShift</h2>
      </div>

      {/* What is it */}
      <section className="about-section glow-card">
        <h3 className="about-section-title">What is EcoShift?</h3>
        <p className="about-body">
          EcoShift is an energy and carbon emissions dashboard built on UK national electricity grid data,
          scaled to simulate a single commercial site. It pairs observed grid readings with ML-predicted
          forecasts so operators and analysts can spot trends, anticipate peaks, and track carbon output.
        </p>
        <ul className="about-feature-list">
          <li><strong>Grid-derived site telemetry</strong> — Hourly energy draw (kWh) and carbon emissions (kgCO₂) derived from UK public APIs (NESO actuals typically lag 24–28 hours; 24H, 7D, and MTD windows are anchored to the latest recorded observation).</li>
          <li><strong>24-hour ML forecast</strong> — An XGBoost model predicts 24 hours ahead from the latest actual reading, anchored with linearly decaying bias correction.</li>
          <li><strong>Configurable alerts</strong> — Set your own thresholds; breach notifications appear instantly when actuals exceed limits within the last 24 hours of observed data.</li>
          <li><strong>CSV exports</strong> — Download timeseries, daily summaries, forecast-only, or alert history reports in UTC and base units (kWh, kgCO₂).</li>
        </ul>
      </section>

      {/* Data sources */}
      <section className="about-section glow-card">
        <h3 className="about-section-title">Data Sources</h3>
        <div className="about-sources-grid">
          {DATA_SOURCES.map(src => (
            <div key={src.name} className="about-source-card">
              <div className="about-source-icon" aria-hidden="true">
                <src.icon size={18} />
              </div>
              <div>
                <h4 className="about-source-name">{src.name}</h4>
                <p className="about-source-detail">{src.detail}</p>
                <a className="about-source-link" href={src.url} target="_blank" rel="noopener noreferrer">
                  {src.url.replace(/^https?:\/\//, '').replace(/\/$/, '')} ↗
                </a>
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* Key metrics */}
      <section className="about-section glow-card">
        <h3 className="about-section-title">What the Data Means</h3>
        <div className="about-metrics-grid">
          <div className="about-metric-item">
            <Database size={16} className="about-metric-icon" aria-hidden="true" />
            <div>
              <strong>Energy Draw (kWh)</strong>
              <span>Simulated single-site hourly electricity consumption: UK national demand (MW) scaled by 0.00001 (e.g. 30,000 MW → 300 kW average) and resampled from half-hourly settlement periods into 1-hour intervals (kWh per hour).</span>
            </div>
          </div>
          <div className="about-metric-item">
            <BarChart3 size={16} className="about-metric-icon" aria-hidden="true" />
            <div>
              <strong>Carbon Emissions (kgCO₂)</strong>
              <span>Estimated hourly CO₂ emissions for the simulated site, calculated as energy draw (kWh) × UK grid carbon intensity (gCO₂/kWh) ÷ 1,000, reflecting the fossil vs. renewable generation mix.</span>
            </div>
          </div>
          <div className="about-metric-item">
            <Cpu size={16} className="about-metric-icon" aria-hidden="true" />
            <div>
              <strong>ML Forecast</strong>
              <span>A 24-hour-ahead prediction from an XGBoost model trained on historical patterns (hour-of-day, day-of-week, lag features, rolling averages). Forecast lines are dashed on the chart.</span>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
