"""
EcoShift API — FastAPI backend serving timeseries data, ML forecasts, and CSV reports.

Endpoints:
    GET /health                      Service readiness (data + model status)
    GET /api/v1/metrics/timeseries   Actuals + 24h ML forecast + alerts (cached 5 min)
    GET /api/v1/metrics/report       CSV export (timeseries / summary / forecast / alerts)
    GET /                            The built dashboard, when frontend/dist exists

Background tasks:
    - Startup refresh when the newest observation is older than the stale limit
    - Hourly data refresh (NESO + Carbon Intensity re-ingestion)
    - Model retraining every 168 hourly refresh cycles, when data advances by more than a week, or when
      there is no model this version can use
"""

import asyncio
import collections
import csv
import io
import json
import logging
import math
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from pydantic import BaseModel

try:
    from slowapi import Limiter, _rate_limit_exceeded_handler
    from slowapi.util import get_remote_address
    from slowapi.errors import RateLimitExceeded
except ImportError:
    # Rate limiting only matters on a shared server; run without it on one computer.
    Limiter = None

from api.config import settings
from ml.ml_forecast import EnergyForecaster

logger = logging.getLogger(__name__)

VALID_RANGES = {"24H", "7D", "MTD"}
VALID_REPORT_TYPES = {"timeseries", "summary", "forecast", "alerts"}
RETRAIN_INTERVAL_REFRESHES = 168  # 168 hourly refreshes = 7 days (~weekly)

# Lazy-loaded ML model — rebuilt on retrain, force-reloaded by setting to None
MODEL_FILE = Path(__file__).parent.parent / "ml" / "forecaster.pkl"
HISTORICAL_FILE = Path(__file__).parent.parent / "data" / "historical_data.parquet"

_model_lock = threading.Lock()
forecaster = None

_cache_lock = threading.Lock()
_forecast_cache = {
    "timestamps": {},  # type: dict[str, float]
    "data": {}         # type: dict[str, dict]
}
_CACHE_MAX_ENTRIES = 20  # maximum number of cached responses before LRU eviction
_cache_generation = 0  # goes up with every clear, so a slower request cannot put old data back

_refresh_count = 0
_last_refresh_at = None   # ISO timestamp of last successful refresh
_last_refresh_error = None  # string description of last refresh error
_refresh_in_progress = False
_refresh_lock = asyncio.Lock()
RETRAIN_ADVANCE_DAYS = 7


def get_forecaster():
    global forecaster
    with _model_lock:
        if forecaster is None and MODEL_FILE.exists():
            forecaster = EnergyForecaster(str(MODEL_FILE))
        return forecaster


def model_needs_training() -> bool:
    """True when there is no model file, or only one this version cannot use."""
    return getattr(get_forecaster(), "artifact", None) is None


def clear_forecast_cache():
    global _cache_generation
    with _cache_lock:
        _cache_generation += 1
        _forecast_cache["timestamps"].clear()
        _forecast_cache["data"].clear()


async def run_subprocess(script: str, backend_dir: str, timeout: float = 600.0) -> bool:
    proc = await asyncio.create_subprocess_exec(
        sys.executable, script,
        cwd=backend_dir,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        logger.error("[%s] timed out after %.1fs and was terminated", script, timeout)
        return False
    if proc.returncode != 0:
        logger.error("[%s] failed (code %d): %s", script, proc.returncode, stderr.decode()[:500])
        return False
    return True


def latest_observation_time() -> Optional[datetime]:
    """Return the newest historical observation as a UTC datetime, or None."""
    if not HISTORICAL_FILE.exists():
        return None
    try:
        import pandas as pd

        df = pd.read_parquet(HISTORICAL_FILE)
        if df.empty:
            return None
        if isinstance(df.index, pd.DatetimeIndex):
            raw = df.index.max()
        else:
            time_col = "timestamp" if "timestamp" in df.columns else df.columns[0]
            raw = df[time_col].max()
        ts = pd.to_datetime(raw, utc=True, errors="coerce")
        if pd.isna(ts):
            return None
        return ts.to_pydatetime()
    except Exception as e:
        logger.warning("Could not read latest observation time: %s", e)
        return None


def data_is_stale(now: Optional[datetime] = None) -> bool:
    """True when observations are missing or older than settings.stale_after_hours."""
    latest = latest_observation_time()
    if latest is None:
        return True
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    age_hours = (current - latest).total_seconds() / 3600.0
    return age_hours > settings.stale_after_hours


def _refresh_retry_seconds() -> float:
    # Keep a floor so a misconfigured retry interval cannot spin in a tight loop.
    return float(max(30, int(settings.refresh_retry_seconds)))


def _refresh_interval_seconds() -> float:
    return float(max(30, int(settings.refresh_interval_seconds)))


async def perform_data_refresh() -> bool:
    """
    Re-ingest live data and retrain when needed.
    Serves the previous parquet/cache until the new file is written.
    Returns True when ingestion succeeded.
    """
    global _refresh_count, forecaster, _last_refresh_at, _last_refresh_error, _refresh_in_progress

    if _refresh_lock.locked():
        logger.warning("Refresh already running; skipping overlapping request.")
        return False

    async with _refresh_lock:
        _refresh_in_progress = True
        backend_dir = str(Path(__file__).parent.parent)
        try:
            _refresh_count += 1
            logger.info("Background refresh #%d...", _refresh_count)
            previous_latest = latest_observation_time()
            ok = await run_subprocess("data/data_ingest.py", backend_dir)
            if not ok:
                _last_refresh_error = "Data ingestion subprocess failed"
                logger.warning("Ingest failed — keeping existing data.")
                return False

            logger.info("Data ingestion complete.")
            clear_forecast_cache()
            _last_refresh_at = datetime.now(timezone.utc).isoformat()
            _last_refresh_error = None

            new_latest = latest_observation_time()
            advanced_enough = False
            if previous_latest is not None and new_latest is not None:
                advanced_enough = (new_latest - previous_latest) > timedelta(days=RETRAIN_ADVANCE_DAYS)
            weekly = _refresh_count % RETRAIN_INTERVAL_REFRESHES == 0
            if advanced_enough or weekly or model_needs_training():
                logger.info("Retraining ML model...")
                trained = await run_subprocess("ml/train_model.py", backend_dir)
                if trained:
                    with _model_lock:
                        forecaster = None  # force lazy reload of new model
                    clear_forecast_cache()
                    logger.info("Model retrained.")
                else:
                    _last_refresh_error = "Model retraining subprocess failed"
                    logger.warning("Model retraining failed — keeping existing model.")
            return True
        except Exception as e:
            _last_refresh_error = "Background refresh raised an exception"
            logger.exception("Background refresh failed: %s", e)
            return False
        finally:
            _refresh_in_progress = False


async def refresh_data_periodically():
    # Free hosts sleep when idle and wake with build-time files, so a stale
    # snapshot must be refreshed immediately instead of waiting one hour.
    if data_is_stale() or model_needs_training():
        logger.info("Newest observation or the model is out of date; refreshing immediately.")
        ok = await perform_data_refresh()
        next_delay = _refresh_interval_seconds() if ok else _refresh_retry_seconds()
    else:
        next_delay = _refresh_interval_seconds()  # build already ran ingest+train

    while True:
        await asyncio.sleep(next_delay)
        ok = await perform_data_refresh()
        next_delay = _refresh_interval_seconds() if ok else _refresh_retry_seconds()


@asynccontextmanager
async def lifespan(app: FastAPI):
    refresh_task = None
    if not settings.disable_background_refresh:
        refresh_task = asyncio.create_task(refresh_data_periodically())
    try:
        yield
    finally:
        if refresh_task is not None:
            refresh_task.cancel()
            try:
                await refresh_task
            except asyncio.CancelledError:
                pass


class _NoLimiter:
    """Stands in for slowapi's Limiter when that package is not installed."""

    def limit(self, _rule: str):
        return lambda endpoint: endpoint


app = FastAPI(title="EcoShift API", lifespan=lifespan)
if Limiter is None:
    limiter = _NoLimiter()
else:
    limiter = Limiter(key_func=get_remote_address)
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

class ErrorResponse(BaseModel):
    error: str
    detail: str
    timestamp: str

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled exception occurred")
    return JSONResponse(
        status_code=500,
        content={
            "error": "Internal Server Error",
            "detail": "An unexpected error occurred.",
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    )

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": exc.detail,
            "detail": exc.detail,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    )

# Setup CORS
origins = settings.cors_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

@app.get("/health")
@limiter.limit("120/minute")
def health(request: Request):
    metrics = None
    metrics_file = Path(__file__).parent.parent / "ml" / "model_metrics.json"
    if metrics_file.exists():
        try:
            with open(metrics_file, "r") as f:
                metrics = json.load(f)
        except Exception as e:
            logger.error(f"Failed to load model metrics: {e}")

    return {
        "status": "ok",
        "data_available": HISTORICAL_FILE.exists(),
        "model_loaded": get_forecaster() is not None,
        "last_refresh_at": _last_refresh_at,
        "last_refresh_error": _last_refresh_error,
        "model_metrics": metrics
    }

def _forecast_accuracy_payload(model) -> Optional[dict]:
    """24-hour backtest numbers of the forecast being served, or None.

    They come with the model itself. The metrics file is on GitHub and the model
    file is not, so after an update the two can describe different models.
    """
    artifact = getattr(model, "artifact", None) or {}
    metrics = artifact.get("metrics") or {}
    payload = {}
    for key in ("energy", "carbon"):
        block = metrics.get(key) or {}
        usable = all(_is_finite_number(block.get(field)) for field in ("mae", "baseline_mae"))
        payload[key] = {
            field: block[field] for field in ("mae", "baseline_mae", "method")
        } if usable else None
    if not any(payload.values()):
        return None
    for field in ("horizon_hours", "backtest_starts", "backtest_days"):
        payload[field] = metrics.get(field)
    return payload


def _get_timeseries_data(range: str = "24H") -> dict:
    """
    Core timeseries computation with thread-safe TTL cache.
    Shared by /api/v1/metrics/timeseries and /api/v1/metrics/report so
    report generation does not double-count rate limits.
    """
    if range not in VALID_RANGES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid range '{range}'. Valid: {sorted(VALID_RANGES)}"
        )

    current_time = time.time()
    cache_ttl = settings.cache_ttl_seconds
    with _cache_lock:
        cached_timestamp = _forecast_cache["timestamps"].get(range, 0)
        cached_data = _forecast_cache["data"].get(range)
        generation = _cache_generation
        if cached_data is not None and (current_time - cached_timestamp) < cache_ttl:
            return cached_data

    import pandas as pd

    if not HISTORICAL_FILE.exists():
        raise HTTPException(status_code=503, detail="No historical data available.")

    # Load full dataset and normalize timestamps to UTC
    df_all = pd.read_parquet(HISTORICAL_FILE)
    df_all = df_all.reset_index()
    time_col = 'timestamp' if 'timestamp' in df_all.columns else df_all.columns[0]
    df_all = df_all.rename(columns={time_col: 'timestamp'})
    df_all['timestamp'] = pd.to_datetime(df_all['timestamp'], utc=True, errors='coerce')
    df_all = df_all.dropna(subset=['timestamp']).sort_values('timestamp').drop_duplicates(subset=['timestamp'], keep='last')

    if df_all.empty:
        raise HTTPException(status_code=503, detail="No historical data available.")

    last_timestamp = df_all['timestamp'].max()
    last_ts_str = last_timestamp.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Display range filter (anchored to latest recorded observation)
    if range == "7D":
        start_time = last_timestamp - timedelta(days=7)
    elif range == "MTD":
        start_time = last_timestamp.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        start_time = last_timestamp - timedelta(hours=24)

    df_display = df_all[df_all['timestamp'] >= start_time].copy()

    # Seasonal features need a week of history; the plain fallback compares its two
    # methods over a week as well, and each of those days needs the week before it.
    df_for_ml = df_all[df_all['timestamp'] >= (last_timestamp - timedelta(days=16))].copy()

    model = get_forecaster()
    if not model:
        raise HTTPException(status_code=503, detail="Model not trained yet.")

    forecast_data = model.generate_forecast(df_for_ml)
    if "error" in forecast_data:
        raise HTTPException(status_code=503, detail=forecast_data["error"])

    if range != "24H":
        # Rebuild timeseries: full historical actuals + future ML predictions
        energy_col = 'energy_draw_kwh' if 'energy_draw_kwh' in df_display.columns else 'energy_draw'
        carbon_col = 'carbon_emissions_kg' if 'carbon_emissions_kg' in df_display.columns else 'carbon_emissions'

        historical_ts = []
        for _, row in df_display.sort_values('timestamp').iterrows():
            ts_str = row['timestamp'].strftime("%Y-%m-%dT%H:%M:%SZ")
            e_val = max(0.0, round(float(row[energy_col]), 2)) if pd.notna(row[energy_col]) else None
            c_val = max(0.0, round(float(row[carbon_col]), 2)) if pd.notna(row[carbon_col]) else None
            historical_ts.append({
                "timestamp": ts_str,
                "energy_draw": {
                    "actual": e_val,
                    "predicted": None
                },
                "carbon_emissions": {
                    "actual": c_val,
                    "predicted": None
                }
            })

        # Future-only predictions strictly after last_timestamp (never sweep missing past hours)
        future_preds = [
            ts for ts in forecast_data.get('timeseries', [])
            if ts.get('timestamp', '') > last_ts_str
        ]

        # Attach prediction to the last actual point (h=0 overlap)
        current_point = next(
            (ts for ts in forecast_data.get('timeseries', [])
             if ts.get('timestamp') == last_ts_str
             and (ts['energy_draw']['predicted'] is not None or ts['carbon_emissions']['predicted'] is not None)),
            None
        )
        if current_point and historical_ts and historical_ts[-1]['timestamp'] == current_point['timestamp']:
            historical_ts[-1]['energy_draw']['predicted'] = current_point['energy_draw']['predicted']
            historical_ts[-1]['carbon_emissions']['predicted'] = current_point['carbon_emissions']['predicted']

        forecast_data['timeseries'] = historical_ts + future_preds
        forecast_data['metadata']['range_start'] = df_display['timestamp'].min().strftime("%Y-%m-%dT%H:%M:%SZ")
        forecast_data['metadata']['range_end'] = (last_timestamp + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        forecast_data['metadata']['latest_actual'] = last_ts_str

    # Evaluate thresholds against latest actual
    from api.alerting import evaluate_thresholds
    if not df_display.empty:
        latest_actual = df_display.sort_values('timestamp').iloc[-1].to_dict()
        realtime_alerts = evaluate_thresholds(latest_actual)
        if "active_alerts" not in forecast_data:
            forecast_data["active_alerts"] = []
        forecast_data["active_alerts"].extend(realtime_alerts)

    forecast_data.setdefault("metadata", {})["forecast_accuracy"] = _forecast_accuracy_payload(model)

    # Evict oldest cache entry if at capacity (LRU eviction) under lock
    with _cache_lock:
        if generation != _cache_generation:
            return forecast_data
        if len(_forecast_cache["data"]) >= _CACHE_MAX_ENTRIES and range not in _forecast_cache["data"]:
            oldest_key = min(_forecast_cache["timestamps"], key=_forecast_cache["timestamps"].get)
            del _forecast_cache["data"][oldest_key]
            del _forecast_cache["timestamps"][oldest_key]
        _forecast_cache["data"][range] = forecast_data
        _forecast_cache["timestamps"][range] = time.time()

    return forecast_data


@app.get("/api/v1/metrics/timeseries")
@limiter.limit("60/minute")
def get_metrics_timeseries(request: Request, range: str = "24H"):
    """
    Returns the unified JSON schema containing timeseries data and alerts.

    For 24H: last 24h actuals + 24h ML forecast.
    For 7D/MTD: full historical actuals for the range + 24h ML forecast appended.
    Responses are cached for settings.cache_ttl_seconds.
    """
    data = _get_timeseries_data(range)
    metadata = dict(data.get("metadata") or {})
    metadata["data_refresh_in_progress"] = _refresh_in_progress
    return {**data, "metadata": metadata}


def _build_timeseries_csv(timeseries: list) -> str:
    """Raw timeseries: one row per hour, actuals + predictions."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Timestamp",
        "Energy Draw Actual (kWh)",
        "Energy Draw Predicted (kWh)",
        "Carbon Emissions Actual (kgCO2)",
        "Carbon Emissions Predicted (kgCO2)",
    ])
    for row in timeseries:
        writer.writerow([
            row.get("timestamp", ""),
            row.get("energy_draw", {}).get("actual", ""),
            row.get("energy_draw", {}).get("predicted", ""),
            row.get("carbon_emissions", {}).get("actual", ""),
            row.get("carbon_emissions", {}).get("predicted", ""),
        ])
    return output.getvalue()


def _is_finite_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _build_summary_csv(timeseries: list) -> str:
    """Daily summary: one row per UTC calendar day with total, peak, average, and hours per metric."""
    days: dict = collections.defaultdict(lambda: {
        "energy_actuals": [], "carbon_actuals": []
    })
    for row in timeseries:
        ts = row.get("timestamp", "")
        if not ts:
            continue
        day = ts[:10]  # "YYYY-MM-DD" (UTC)
        e_actual = row.get("energy_draw", {}).get("actual")
        c_actual = row.get("carbon_emissions", {}).get("actual")
        has_e = _is_finite_number(e_actual)
        has_c = _is_finite_number(c_actual)
        if has_e:
            days[day]["energy_actuals"].append(float(e_actual))
        if has_c:
            days[day]["carbon_actuals"].append(float(c_actual))

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Date",
        "Energy Hours",
        "Total Energy Draw (kWh)",
        "Peak Energy Draw (kWh)",
        "Avg Hourly Energy Draw (kWh)",
        "Carbon Hours",
        "Total Carbon Emissions (kgCO2)",
        "Peak Carbon Emissions (kgCO2)",
        "Avg Hourly Carbon Emissions (kgCO2)",
    ])
    for day in sorted(days.keys()):
        e = days[day]["energy_actuals"]
        c = days[day]["carbon_actuals"]
        writer.writerow([
            day,
            len(e),
            round(sum(e), 2) if e else "",
            round(max(e), 2) if e else "",
            round(sum(e) / len(e), 2) if e else "",
            len(c),
            round(sum(c), 2) if c else "",
            round(max(c), 2) if c else "",
            round(sum(c) / len(c), 2) if c else "",
        ])
    return output.getvalue()


def _build_forecast_csv(timeseries: list) -> str:
    """24-hour ML forecast: future-only predicted rows strictly after the latest actual."""
    actual_timestamps = [
        row.get("timestamp", "")
        for row in timeseries
        if _is_finite_number(row.get("energy_draw", {}).get("actual"))
        or _is_finite_number(row.get("carbon_emissions", {}).get("actual"))
    ]
    latest_actual_ts = max(actual_timestamps) if actual_timestamps else None

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Forecast Timestamp",
        "Predicted Energy Draw (kWh)",
        "Predicted Carbon Emissions (kgCO2)",
    ])
    for row in timeseries:
        ts = row.get("timestamp", "")
        e = row.get("energy_draw", {})
        c = row.get("carbon_emissions", {})
        e_actual = e.get("actual")
        c_actual = c.get("actual")
        e_pred = e.get("predicted")
        c_pred = c.get("predicted")
        # Future-only: strictly after the latest actual and no actual values recorded
        if (
            e_actual is None
            and c_actual is None
            and (e_pred is not None or c_pred is not None)
            and (latest_actual_ts is None or ts > latest_actual_ts)
        ):
            writer.writerow([
                ts,
                "" if e_pred is None else e_pred,
                "" if c_pred is None else c_pred,
            ])
    return output.getvalue()


def _build_alerts_csv(timeseries: list, energy_threshold: float = 300.0, carbon_threshold: float = 60.0) -> str:
    """Alert history: every hour where an actual reading breached a threshold."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Timestamp",
        "Alert Type",
        "Metric",
        "Actual Value",
        "Threshold",
        "Excess",
    ])
    for row in timeseries:
        ts = row.get("timestamp", "")
        e_actual = row.get("energy_draw", {}).get("actual")
        c_actual = row.get("carbon_emissions", {}).get("actual")
        if _is_finite_number(e_actual) and e_actual > energy_threshold:
            writer.writerow([
                ts,
                "PEAK_GRID_DRAW",
                "Energy Draw (kWh)",
                round(e_actual, 2),
                energy_threshold,
                round(e_actual - energy_threshold, 2),
            ])
        if _is_finite_number(c_actual) and c_actual > carbon_threshold:
            writer.writerow([
                ts,
                "HIGH_CARBON_EMISSIONS",
                "Carbon Emissions (kgCO2)",
                round(c_actual, 2),
                carbon_threshold,
                round(c_actual - carbon_threshold, 2),
            ])
    return output.getvalue()


@app.get("/api/v1/metrics/report")
@limiter.limit("60/minute")
def generate_report(
    request: Request,
    type: str = "timeseries",
    range: str = "24H",
    energy_threshold: Optional[float] = None,
    carbon_threshold: Optional[float] = None,
):
    """
    Generates a CSV report.

    type:
      - timeseries  — hourly actuals + ML predictions  (range: 24H / 7D / MTD)
      - summary     — daily aggregates (total, peak, avg)  (range: 7D / MTD)
      - forecast    — 24-hour ML-only future predictions
      - alerts      — historical threshold breaches  (range: 24H / 7D / MTD)

    range: 24H | 7D | MTD  (ignored for forecast type)
    """
    if type not in VALID_REPORT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown report type '{type}'. Valid: {sorted(VALID_REPORT_TYPES)}"
        )

    # Forecast always uses 24H window (future-only rows, range irrelevant)
    fetch_range = "24H" if type == "forecast" else range
    if fetch_range not in VALID_RANGES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid range '{range}'. Valid: {sorted(VALID_RANGES)}"
        )

    resolved_energy_threshold = (
        settings.peak_grid_draw if energy_threshold is None else energy_threshold
    )
    resolved_carbon_threshold = (
        settings.max_carbon_emissions if carbon_threshold is None else carbon_threshold
    )
    if (
        not math.isfinite(resolved_energy_threshold)
        or resolved_energy_threshold < 0
        or not math.isfinite(resolved_carbon_threshold)
        or resolved_carbon_threshold < 0
    ):
        raise HTTPException(
            status_code=400,
            detail="Thresholds must be finite non-negative numbers."
        )

    data = _get_timeseries_data(fetch_range)
    timeseries = data.get("timeseries", [])

    if type == "timeseries":
        csv_content = _build_timeseries_csv(timeseries)
        type_label = "Timeseries"
    elif type == "summary":
        csv_content = _build_summary_csv(timeseries)
        type_label = "DailySummary"
    elif type == "forecast":
        csv_content = _build_forecast_csv(timeseries)
        type_label = "Forecast"
    else:  # alerts
        csv_content = _build_alerts_csv(
            timeseries, resolved_energy_threshold, resolved_carbon_threshold
        )
        type_label = "AlertHistory"

    # Add UTF-8 BOM to prevent Excel encoding issues
    csv_content = "\ufeff" + csv_content

    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    range_label = "" if type == "forecast" else f"_{fetch_range}"
    filename = f"EcoShift_{type_label}{range_label}_{date_str}.csv"

    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(iter([csv_content]), media_type="text/csv", headers=headers)


# Serve the built dashboard from the same address, so one process is enough to use
# the app. Mounted last: every API route above is matched first.
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if (FRONTEND_DIST / "index.html").is_file():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="dashboard")
