# EcoShift

EcoShift shows Taiwan's and Great Britain's electricity demand on one page (switching between 台灣 and 英國). It runs on your own computer only.

## Start

```bash
./run.sh
```

Open http://127.0.0.1:8000. The page must be built once: `cd frontend && npm install && npm run build`. `run.sh` uses a Python that already has the backend packages (Anaconda is enough).

## What it shows

- Demand now, in GW, compared with the same hour yesterday
- CO2 per kWh, marked low (below 100), medium (100-200) or high (above 200)
- The next forecast peak
- Measured hours as a solid line and the next 24 hours as a dashed line
- How far the forecast has been off, against "same as yesterday"

Times on the page are UK time.

## Data

| Source | What | How late |
|--------|------|----------|
| Elexon demand outturn | Half-hourly GB demand for the last day | About 30-60 minutes |
| NESO demand | Half-hourly GB demand before that | 24-28 hours |
| Carbon Intensity API | gCO2/kWh, half-hourly | About 30 minutes |

NESO is kept wherever both demand sources have a reading. If Elexon fails, NESO is used alone.

Hourly demand is the mean of the two half hours, in GW. Tonnes of CO2 per hour = demand (GW) x CO2 per kWh. A last hour with only one half hour is left out.

The server refreshes when it starts and every 15 minutes after that. The page asks the server once a minute.

The Carbon Intensity API has gaps of its own (for example 19 to 22 December 2026). The page says how many hours are missing.

Files: `backend/data/demand.parquet` and `backend/ml/forecaster_gw.pkl`.

## Taiwan

The Taiwan tab opens first and uses public Taipower open data (no account needed), shown in Taiwan time:

| Source | What | How often |
|--------|------|-----------|
| `d006001/001.json` | Net generation by unit (MW), grouped into 燃氣, 燃煤, 風力, 太陽能, 水力, 核能, 汽電共生, 儲能, 其他 (charging storage excluded) | Every 15 minutes |
| `d006020/001.json` | Current load, Taipower's peak forecast for today, and yesterday's peak (in 萬瓩, converted to GW) | Every 15 minutes |
| `d006005/001.csv` | Daily peak load and reserve rate since 1 January of last year | At most once a day |

Every reading (time, load, and each generation group) is stored in `backend/data/taiwan.parquet`, one row per timestamp, so the 24-hour curve grows while the server runs. EcoShift does not compute its own forecast for Taiwan; today's peak and reserve rate come directly from Taipower.

## Forecast

Each hour of the next 24 uses only readings known at the forecast start. A backtest over the last 14 days picks, for demand and for CO2, the method with the smallest average error among:

- a trained model
- the same hour yesterday
- the same hour last week

The model is trained again when it is a week old.

## API

| Path | Result |
|------|--------|
| `GET /health` | Data and model status (including Taiwan data age) |
| `GET /api/v1/taiwan` | Latest Taiwan load, generation mix, Taipower peak forecast, 24h curve, and 12-month daily peaks |
| `GET /api/v1/metrics/timeseries?range=24H\|7D\|MTD` | Hourly actuals and forecast. `energy_draw` is GW, `carbon_emissions` is tCO2/h |
| `GET /api/v1/metrics/report?type=timeseries\|summary\|forecast&range=...` | CSV download |

## Tests

```bash
/opt/anaconda3/bin/python3 -B -m pytest -q -p no:cacheprovider tests
```

Playwright tests live in `tests/` and answer the API themselves. They need the built page or the Vite dev server.
