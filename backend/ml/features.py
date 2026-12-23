"""
Shared 24-hour-ahead features for training and forecasting.

Every value used for hour h after a forecast start is taken from observations
at or before that start, so training and serving cannot drift apart.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

HORIZON_HOURS = 24
WEEK_HOURS = 168
FEATURE_COLUMNS = [
    "horizon",
    "hour",
    "dayofweek",
    "month",
    "last_energy",
    "last_carbon",
    "mean24_energy",
    "mean24_carbon",
    "lag24_energy",
    "lag24_carbon",
    "lag48_energy",
    "lag48_carbon",
    "lag168_energy",
    "lag168_carbon",
]

METHOD_XGBOOST = "xgboost"
METHOD_YESTERDAY = "same_hour_yesterday"
METHOD_WEEK_AGO = "same_hour_week_ago"
PLAIN_BASELINES = (METHOD_YESTERDAY, METHOD_WEEK_AGO)


def prepare_hourly(df: pd.DataFrame) -> pd.DataFrame:
    """Return a UTC hourly frame with energy_draw and carbon_emissions columns."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["energy_draw", "carbon_emissions"])

    out = df.copy()
    if "timestamp" in out.columns:
        out["datetime"] = pd.to_datetime(out["timestamp"], utc=True, errors="coerce")
    elif isinstance(out.index, pd.DatetimeIndex):
        out = out.reset_index()
        time_col = "timestamp" if "timestamp" in out.columns else out.columns[0]
        out["datetime"] = pd.to_datetime(out[time_col], utc=True, errors="coerce")
    else:
        time_col = out.columns[0]
        out["datetime"] = pd.to_datetime(out[time_col], utc=True, errors="coerce")

    out = out.dropna(subset=["datetime"]).sort_values("datetime")
    out = out.drop_duplicates(subset=["datetime"], keep="last")

    if "energy_draw" not in out.columns:
        if "energy_draw_kwh" in out.columns:
            out["energy_draw"] = out["energy_draw_kwh"]
        else:
            out["energy_draw"] = (
                out.get("solar_kwh", 0) + out.get("wind_kwh", 0) + out.get("grid_kwh", 0)
            )
    if "carbon_emissions" not in out.columns:
        if "carbon_emissions_kg" in out.columns:
            out["carbon_emissions"] = out["carbon_emissions_kg"]
        else:
            out["carbon_emissions"] = out.get("grid_kwh", 0) * 0.45

    out = out.set_index("datetime")[["energy_draw", "carbon_emissions"]].astype(float)
    if out.empty:
        return out
    full_index = pd.date_range(out.index.min(), out.index.max(), freq="1h", tz="UTC")
    return out.reindex(full_index)


def _finite(value) -> bool:
    try:
        return value is not None and np.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def value_at(series: pd.Series, ts: pd.Timestamp) -> float:
    if ts in series.index and _finite(series.loc[ts]):
        return float(series.loc[ts])
    return float("nan")


def last_known(series: pd.Series, start: pd.Timestamp) -> float:
    known = series.loc[:start].dropna()
    if known.empty:
        return float("nan")
    return float(known.iloc[-1])


def mean_last_hours(series: pd.Series, start: pd.Timestamp, hours: int = 24) -> float:
    window_start = start - pd.Timedelta(hours=hours - 1)
    vals = series.loc[window_start:start].dropna()
    if vals.empty:
        return float("nan")
    return float(vals.mean())


def history_until(hourly: pd.DataFrame, start: pd.Timestamp) -> pd.DataFrame:
    """Drop every row after the forecast start so later values cannot leak in."""
    if hourly.empty:
        return hourly
    return hourly.loc[:start]


def feature_row(hourly: pd.DataFrame, start: pd.Timestamp, horizon: int) -> dict:
    """Features for one future hour, using only observations at or before start."""
    known = history_until(hourly, start)
    target = start + pd.Timedelta(hours=horizon)
    energy = known["energy_draw"] if not known.empty else pd.Series(dtype=float)
    carbon = known["carbon_emissions"] if not known.empty else pd.Series(dtype=float)
    return {
        "horizon": int(horizon),
        "hour": int(target.hour),
        "dayofweek": int(target.dayofweek),
        "month": int(target.month),
        "last_energy": last_known(energy, start) if not known.empty else float("nan"),
        "last_carbon": last_known(carbon, start) if not known.empty else float("nan"),
        "mean24_energy": mean_last_hours(energy, start, 24) if not known.empty else float("nan"),
        "mean24_carbon": mean_last_hours(carbon, start, 24) if not known.empty else float("nan"),
        "lag24_energy": value_at(energy, target - pd.Timedelta(hours=24)),
        "lag24_carbon": value_at(carbon, target - pd.Timedelta(hours=24)),
        "lag48_energy": value_at(energy, target - pd.Timedelta(hours=48)),
        "lag48_carbon": value_at(carbon, target - pd.Timedelta(hours=48)),
        "lag168_energy": value_at(energy, target - pd.Timedelta(hours=168)),
        "lag168_carbon": value_at(carbon, target - pd.Timedelta(hours=168)),
    }


def feature_frame(hourly: pd.DataFrame, start: pd.Timestamp, horizon: int = HORIZON_HOURS) -> pd.DataFrame:
    rows = [feature_row(hourly, start, h) for h in range(1, horizon + 1)]
    return pd.DataFrame(rows, columns=FEATURE_COLUMNS)


def seasonal_forecast(
    hourly: pd.DataFrame,
    start: pd.Timestamp,
    metric: str,
    lag_hours: int,
    horizon: int = HORIZON_HOURS,
) -> np.ndarray:
    """Repeat the value from lag_hours earlier; fall back to the last known reading."""
    known = history_until(hourly, start)
    series = known[metric] if not known.empty else pd.Series(dtype=float)
    fallback = last_known(series, start) if not known.empty else float("nan")
    preds = []
    for h in range(1, horizon + 1):
        target = start + pd.Timedelta(hours=h)
        value = value_at(series, target - pd.Timedelta(hours=lag_hours))
        preds.append(value if _finite(value) else fallback)
    return np.asarray(preds, dtype=float)


def yesterday_forecast(hourly: pd.DataFrame, start: pd.Timestamp, metric: str) -> np.ndarray:
    return seasonal_forecast(hourly, start, metric, 24)


def week_ago_forecast(hourly: pd.DataFrame, start: pd.Timestamp, metric: str) -> np.ndarray:
    return seasonal_forecast(hourly, start, metric, 168)


def build_training_table(hourly: pd.DataFrame) -> pd.DataFrame:
    """One row per (start, horizon) whose target hour exists in the series."""
    if hourly.empty:
        return pd.DataFrame()

    rows = []
    first_start = hourly.index.min() + pd.Timedelta(hours=WEEK_HOURS)
    last_start = hourly.index.max() - pd.Timedelta(hours=1)
    start = first_start
    while start <= last_start:
        for h in range(1, HORIZON_HOURS + 1):
            target = start + pd.Timedelta(hours=h)
            if target > hourly.index.max():
                break
            row = feature_row(hourly, start, h)
            row["start"] = start
            row["target_time"] = target
            row["energy_draw"] = value_at(hourly["energy_draw"], target)
            row["carbon_emissions"] = value_at(hourly["carbon_emissions"], target)
            rows.append(row)
        start += pd.Timedelta(hours=1)
    return pd.DataFrame(rows)
