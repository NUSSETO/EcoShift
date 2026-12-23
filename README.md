# EcoShift

EcoShift shows Great Britain's electricity demand and CO2 on one page, with a 24-hour forecast. It runs on your own computer only.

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

## Forecast

Each hour of the next 24 uses only readings known at the forecast start. A backtest over the last 14 days picks, for demand and for CO2, the method with the smallest average error among:

- a trained model
- the same hour yesterday
- the same hour last week

The model is trained again when it is a week old.

## API

| Path | Result |
|------|--------|
| `GET /health` | Data and model status |
| `GET /api/v1/metrics/timeseries?range=24H\|7D\|MTD` | Hourly actuals and forecast. `energy_draw` is GW, `carbon_emissions` is tCO2/h |
| `GET /api/v1/metrics/report?type=timeseries\|summary\|forecast&range=...` | CSV download |

## Tests

```bash
/opt/anaconda3/bin/python3 -B -m pytest -q -p no:cacheprovider tests
```

Playwright tests live in `tests/` and answer the API themselves. They need the built page or the Vite dev server.
