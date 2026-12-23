# EcoShift

**Real-time UK Energy & Carbon Emissions Dashboard**

**Runs on your own computer:** `./run.sh` opens it at http://127.0.0.1:8000

EcoShift monitors UK national electricity grid demand and carbon intensity in real time. It pairs live government data with a 24-hour forecast, configurable threshold alerts, and downloadable CSV reports — all presented through a dark-themed React dashboard.

---

## Architecture

```
frontend/          React 19 + Vite SPA
  src/
    App.jsx            Root layout, client-side alert evaluation, tab routing
    api/useData.js     Data-fetching hook (polling with exponential backoff)
    components/
      OverlayChart.jsx      Recharts line chart (actual vs predicted overlay)
      AlertPanel.jsx        Header alert cards (dismissible, dual-metric)
      Controls.jsx          Time-range + metric toggle bar
      Reports.jsx           CSV export cards (timeseries / summary / forecast / alerts)
      About.jsx             Data-source info and metric glossary
      SettingsModal.jsx     Unit preference + threshold configuration
      SkeletonDashboard.jsx Loading skeleton state
      ErrorBoundary.jsx     Top-level React error boundary
    context/
      SettingsContext.jsx   Persisted settings (localStorage)
      useSettings.js        Settings context hook + unit conversion helper

backend/           Python 3.11 — FastAPI
  api/
    config.py          Pydantic settings (env-configurable)
    main.py            API endpoints, in-memory cache, background refresh
    alerting.py        Threshold evaluation (env-configurable)
  data/
    data_ingest.py     NESO + Carbon Intensity API fetch -> Parquet
  ml/
    features.py        Shared 24-hour-ahead features (known at forecast start)
    train_model.py     Rolling-origin backtest and method selection
    ml_forecast.py     24-hour inference using the chosen method
```

### Data Flow

```
NESO National Grid API ---+
                          +--> data_ingest.py --> historical_data.parquet
Carbon Intensity API -----+                              |
                                                         v
                                               train_model.py --> forecaster.pkl
                                                         |
                                                         v
                                               FastAPI (main.py)
                                                   |         |
                                            /timeseries   /report
                                                   |         |
                                                   v         v
                                               React SPA (Vite)
```

---

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Service readiness check (data + model status) |
| `GET` | `/api/v1/metrics/timeseries?range=24H\|7D\|MTD` | Timeseries JSON — actuals + 24h forecast + alerts |
| `GET` | `/api/v1/metrics/report?type=...&range=...` | CSV download (types: `timeseries`, `summary`, `forecast`, `alerts`) |

### Timeseries Response Schema

```json
{
  "metadata": {
    "device_or_site_id": "site_001",
    "timezone": "UTC",
    "range_start": "2026-03-09T12:00:00Z",
    "range_end": "2026-03-11T12:00:00Z",
    "latest_actual": "2026-03-10T12:00:00Z",
    "data_refresh_in_progress": false,
    "units": { "energy_draw": "kWh", "carbon_emissions": "kgCO2" }
  },
  "timeseries": [
    {
      "timestamp": "2026-03-10T12:00:00Z",
      "energy_draw": { "actual": 283.5, "predicted": 283.5 },
      "carbon_emissions": { "actual": 54.2, "predicted": 54.2 }
    }
  ],
  "active_alerts": []
}
```

---

## Data Sources

| Source | What it provides | Update frequency |
|--------|-----------------|------------------|
| [NESO National Grid](https://data.nationalgrideso.com/) (resource `177f6fa4`) | UK national electricity demand (MW) per half-hour settlement period | Daily — typically lags **24-28 hours** behind real time |
| [Carbon Intensity API](https://carbonintensity.org.uk/) | Grid carbon intensity (gCO2/kWh) — actual + forecast | Half-hourly |

### Derived Metrics

- **Energy Draw (kWh)** — National demand (MW) scaled by `0.00001 * 1000` to simulate a single-site reading, resampled to hourly.
- **Carbon Emissions (kgCO2)** — `energy_draw_kwh * intensity_gCO2_per_kWh / 1000`.

---

## 24-hour Forecast

- **Honest horizon**: Every input for hour *h* is known at the forecast start. Training and serving share one feature function in `backend/ml/features.py`.
- **Features**: hour, day of week, month, horizon *h*, last observed value, last-24-hour mean, same hour yesterday, same hour two days ago, and same hour one week ago.
- **Model**: a separate `XGBRegressor` for energy and for carbon (200 trees, max depth 4, learning rate 0.05).
- **Method choice**: a rolling-origin backtest over the most recent days (at least 7 when the data allows) refits without using observations after each start. For energy and for carbon, the served method is the one with the lowest 24-hour MAE among XGBoost, same hour yesterday, and same hour one week ago. A method that loses is never served.
- **Metrics**: `model_metrics.json` reports those 24-hour-ahead MAE / RMSE / R² values, plus `horizon_hours`, `backtest_starts`, the chosen `method`, and `baseline_mae` (same hour yesterday).
- **Missing carbon**: hours without a carbon reading stay empty in the actuals. The forecast still runs from the last known carbon value and seasonal lags that exist.
- **Old model files**: a pickle from the previous one-hour-ahead trainer is ignored. The app serves the better plain baseline and trains a new model right after it starts.
- **Retraining**: Automatic — every 168 hourly background refreshes (~weekly), whenever a refresh moves the newest observation forward by more than 7 days, and when the model file is missing or from an older version.

---

## Alert System

The dashboard UI evaluates alerts **client-side** in `App.jsx` so they react instantly when the user adjusts thresholds in Settings, with no network round-trip. The backend also appends server-side alerts (forecast breaches from `ml_forecast.py` and latest-actual breaches from `alerting.py`) to `/api/v1/metrics/timeseries`.

- The 24-hour scan window is anchored to the **latest actual data timestamp** (not `Date.now()`) because NESO data lags 24-28h.
- Two independent alerts: `PEAK_GRID_DRAW` (energy) and `HIGH_CARBON_EMISSIONS` (carbon).
- Default thresholds: **300 kWh** energy, **60 kgCO2** carbon (configurable via Settings).

---

## Local Development

### Prerequisites

- Python 3.11+
- Node.js 18+

### Quick Start

```bash
./run.sh
```

One process serves both the page and the API. It uses the first Python that already has the needed packages (`backend/.venv`, then Anaconda), updates old data by itself, and opens the browser. The page has to be built once: `cd frontend && npm install && npm run build`.

### Development

`./run_all.sh` installs everything and starts both servers with live reload, or step by step:

```bash
# 1. Clone
git clone <repo-url> && cd ecoshift

# 2. Backend
cd backend
pip install -r requirements.txt
python data/data_ingest.py          # fetch live data -> .parquet
python ml/train_model.py            # train model -> forecaster.pkl
uvicorn api.main:app --reload --port 8000

# 3. Frontend (new terminal)
cd frontend
npm install
npm run dev -- --port 3000
```

- **Backend API**: http://localhost:8000 (Swagger docs at `/docs`)
- **Frontend UI**: http://localhost:3000

### Environment Variables (Backend)

| Variable | Default | Description |
|----------|---------|-------------|
| `ALLOWED_ORIGINS` | `http://localhost:5173,http://localhost:3000,http://127.0.0.1:5500` | CORS origins (comma-separated) |
| `PEAK_GRID_DRAW` | `300.0` | Backend alert threshold for energy (kWh) |
| `MAX_CARBON_EMISSIONS` | `60.0` | Backend alert threshold for carbon (kgCO2) |
| `DISABLE_BACKGROUND_REFRESH` | `false` | Set to `true` or `1` to skip hourly data refresh |
| `CACHE_TTL_SECONDS` | `300` | In-memory timeseries cache TTL in seconds |
| `STALE_AFTER_HOURS` | `36` | If the newest observation is older than this at startup, refresh immediately |
| `REFRESH_INTERVAL_SECONDS` | `3600` | Delay between successful background refreshes |
| `REFRESH_RETRY_SECONDS` | `300` | Delay before retrying a failed refresh |

### Environment Variables (Frontend)

| Variable | Default | Description |
|----------|---------|-------------|
| `VITE_API_URL` | `http://localhost:8000` in development, empty in a build | Backend API base URL; empty means the server the page was opened from |

---

## Deployment (optional)

There is no public site. These are the settings to use if you want to host it yourself.

### Backend -> Render

`render.yaml` documents the intended config, but for an **existing Render service** the dashboard settings take precedence — set these manually:

| Setting | Value |
|---------|-------|
| Root Directory | *(blank)* |
| Build Command | `cd backend && pip install -r requirements.txt && python data/data_ingest.py && python ml/train_model.py` |
| Start Command | `cd backend && uvicorn api.main:app --host 0.0.0.0 --port $PORT` |

**Environment variables** (set in Render dashboard):

| Variable | Value |
|----------|-------|
| `PYTHON_VERSION` | `3.11.0` |
| `ALLOWED_ORIGINS` | The address of your front end |
| `PEAK_GRID_DRAW` | `250.0` |
| `MAX_CARBON_EMISSIONS` | `150.0` |

`runtime.txt` at the repo root also pins Python to 3.11 as a fallback.

The build runs data ingestion and model training on each deploy — Render's filesystem is ephemeral so `.parquet` and `.pkl` are always rebuilt fresh.

### Frontend -> Netlify

`netlify.toml` at the repo root handles all build config automatically when connected to GitHub:

```toml
[build]
  base    = "frontend"
  command = "npm run build"
  publish = "dist"
```

Set `VITE_API_URL` in `frontend/.env.production` to your backend's address before you build; it is empty by default because `run.sh` serves the page and the API together.

---

## Testing

Tests live in `/tests/` (pytest backend API + performance tests, and Playwright E2E + filtering specs).

```bash
# Backend API and async non-blocking tests (in-process via TestClient / ASGITransport)
pytest tests/test_backend_api.py tests/test_performance.py tests/test_forecast.py

# Frontend E2E & filtering tests (from the tests/ directory)
npx playwright test
```

---

## Project Structure

```
EcoShift/
├── backend/
│   ├── api/
│   │   ├── config.py            # Environment-backed settings
│   │   ├── main.py              # FastAPI app, endpoints, cache, background tasks
│   │   └── alerting.py          # Threshold evaluation
│   ├── data/
│   │   └── data_ingest.py       # NESO + Carbon Intensity -> Parquet
│   ├── ml/
│   │   ├── features.py          # Shared 24-hour-ahead features
│   │   ├── train_model.py       # Backtest and method selection
│   │   └── ml_forecast.py       # 24-hour inference
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── App.jsx              # Layout, routing, alert evaluation
│   │   ├── main.jsx             # React entry point
│   │   ├── index.css            # Full stylesheet (dark theme, responsive)
│   │   ├── api/useData.js       # Data-fetching hook
│   │   ├── components/          # UI components
│   │   └── context/             # Settings context (localStorage) + helpers
│   ├── package.json
│   └── vite.config.js
├── tests/
│   ├── test_backend_api.py      # Backend API, CSV, ML, and ingest pytest suite
│   ├── test_forecast.py         # 24-hour forecast leakage, baselines, gaps, old models
│   ├── test_performance.py      # Async non-blocking test
│   ├── e2e_frontend.spec.js     # Playwright E2E
│   ├── test_filtering.spec.js   # Playwright filtering & attribution spec
│   └── playwright.config.js
├── render.yaml                  # Render deployment config reference
├── netlify.toml                 # Netlify build config (base/command/publish)
├── runtime.txt                  # Pins Python 3.11 for Render
└── README.md
```
