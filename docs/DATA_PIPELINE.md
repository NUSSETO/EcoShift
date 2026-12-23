# EcoShift Data Pipeline

## Overview

The data ingestion pipeline fetches live data from two UK government APIs, merges and resamples them into a single hourly Parquet file, which is then used by the ML model and the FastAPI backend.

## Data Sources

1. **National Grid ESO (NESO)**
   - **Dataset**: Demand Data Update (resource `177f6fa4`, daily updated)
   - **Metric**: National Demand (`ND`) in MW
   - **Interval**: 30-minute GB settlement periods (`Europe/London` local time — 48 periods normally, 46 on spring clock-change day, 50 on autumn clock-change day)
   - **Lag**: Data typically arrives **24-28 hours** behind real time
   - **Normalization**: National demand is scaled by `0.00001` to simulate a single site. For example, `30,000 MW * 0.00001 = 0.3 MW = 300 kW`. Averaged over 1-hour intervals, average kW = kWh per hour.

2. **UK Carbon Intensity API**
   - **Metric**: Grid carbon intensity in `gCO2/kWh`
   - **Interval**: 30 minutes (UTC timestamps)
   - **Matching**: Carbon data is fetched for the exact timeframe that NESO data covers (extended by 30 minutes to include the final settlement period), ensuring alignment even when NESO data is delayed.

## ETL Process (`backend/data/data_ingest.py`)

1. **Extract**: Fetch data from both APIs. The fetch limit is calculated dynamically to cover about 8 weeks, and at least month-to-date (including the full previous month during the first 3 days of a month to account for NESO's 24-28h lag), plus a 2-day and DST buffer. The Carbon Intensity API is queried in chunks of at most 14 days. Retries up to 3 times on failure. The 24H, 7D, and MTD views still show the same time ranges as before; the extra history is used by the forecast.
2. **Transform**:
   - Convert GB settlement date/period (`Europe/London`) to UTC-aware timestamps
   - Left join with Carbon Intensity on UTC timestamp index (a carbon outage leaves only the carbon value empty)
   - Fill missing carbon actuals with forecast values
   - Compute half-hourly scaled power (`energy_draw_kwh`) and demand-weighted carbon rate (`carbon_emissions_kg = energy_draw_kwh * intensity / 1000`)
   - Resample to 1-hour intervals (mean)
3. **Load**: Atomically save to `backend/data/historical_data.parquet`. A healthy existing file is kept when the new snapshot is a partial outage (fewer than 48 rows), older than the current latest observation, or substantially smaller than both the existing file and the intended fetch window.

## Refresh Mechanisms

### Background Refresh (Production)

The FastAPI backend runs a background task (`refresh_data_periodically` in `main.py`) that:
- At startup, if the newest observation is older than **36 hours** (`STALE_AFTER_HOURS`), refreshes immediately in the background without delaying `/health`
- Re-ingests data every **1 hour** after that
- Retrains the ML model every **168 hourly refreshes** (~weekly), and also when a refresh moves the newest observation forward by more than **7 days**
- Retries a failed refresh after **5 minutes** rather than waiting a full hour
- Serves the previous parquet file and cache until a successful ingest finishes, and never runs two refreshes at once
- Sets `metadata.data_refresh_in_progress` on `/api/v1/metrics/timeseries` so the dashboard can poll sooner
- Can be disabled with `DISABLE_BACKGROUND_REFRESH=true` (or `1`)

### Cron Job (Optional)

For standalone ingestion outside the API process:

```bash
# cron_pipeline.sh — runs data_ingest.py from the backend directory
0 1 * * * /path/to/EcoShift/cron_pipeline.sh >> /tmp/ecoshift_cron.log 2>&1
```

### Build-time Bootstrap (Render Deploy)

On Render, the filesystem is ephemeral. The `buildCommand` in `render.yaml` runs both ingestion and training on every deploy:

```yaml
buildCommand: "cd backend && pip install -r requirements.txt && python data/data_ingest.py && python ml/train_model.py"
```
