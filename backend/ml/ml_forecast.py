"""
24-hour forecast from the latest observation.

Uses the shared feature function so every input is known at the forecast
start. An old one-hour-ahead pickle is ignored; the better plain baseline is
served until the next training run.
"""

import logging
import os
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

_ML_DIR = Path(__file__).resolve().parent
if str(_ML_DIR) not in sys.path:
    sys.path.insert(0, str(_ML_DIR))

from features import (
    FEATURE_COLUMNS,
    HORIZON_HOURS,
    METHOD_WEEK_AGO,
    METHOD_XGBOOST,
    METHOD_YESTERDAY,
    WEEK_HOURS,
    feature_frame,
    last_known,
    prepare_hourly,
    week_ago_forecast,
    yesterday_forecast,
)

logger = logging.getLogger(__name__)
ARTIFACT_VERSION = 2


def _is_current_artifact(obj) -> bool:
    return (
        isinstance(obj, dict)
        and obj.get("version") == ARTIFACT_VERSION
        and "energy_method" in obj
        and "carbon_method" in obj
    )


def _fallback_method(hourly: pd.DataFrame, start: pd.Timestamp, metric: str) -> str:
    """Pick the plain baseline with the lower recent 24-hour error, else yesterday."""
    last_eval = start - pd.Timedelta(hours=HORIZON_HOURS)
    # Before this, "a week ago" would fall outside the history and be scored as a flat line.
    first_eval = max(hourly.index.min() + pd.Timedelta(hours=WEEK_HOURS), last_eval - pd.Timedelta(days=7))
    if last_eval < first_eval:
        return METHOD_YESTERDAY

    errors = {METHOD_YESTERDAY: [], METHOD_WEEK_AGO: []}
    origin = first_eval
    while origin <= last_eval:
        actuals = []
        yday = yesterday_forecast(hourly, origin, metric)
        week = week_ago_forecast(hourly, origin, metric)
        for h in range(1, HORIZON_HOURS + 1):
            target = origin + pd.Timedelta(hours=h)
            if target not in hourly.index or not np.isfinite(hourly.at[target, metric]):
                actuals.append(np.nan)
            else:
                actuals.append(float(hourly.at[target, metric]))
        actuals = np.asarray(actuals, dtype=float)
        mask = np.isfinite(actuals) & np.isfinite(yday)
        if mask.any():
            errors[METHOD_YESTERDAY].append(float(np.mean(np.abs(actuals[mask] - yday[mask]))))
        mask_w = np.isfinite(actuals) & np.isfinite(week)
        if mask_w.any():
            errors[METHOD_WEEK_AGO].append(float(np.mean(np.abs(actuals[mask_w] - week[mask_w]))))
        origin += pd.Timedelta(hours=12)

    yday_mae = float(np.mean(errors[METHOD_YESTERDAY])) if errors[METHOD_YESTERDAY] else np.inf
    week_mae = float(np.mean(errors[METHOD_WEEK_AGO])) if errors[METHOD_WEEK_AGO] else np.inf
    return METHOD_WEEK_AGO if week_mae < yday_mae else METHOD_YESTERDAY


class EnergyForecaster:
    def __init__(self, model_path: str):
        try:
            loaded = joblib.load(model_path)
        except Exception as exc:  # e.g. written by another scikit-learn or XGBoost version
            logger.warning("Could not read %s: %s", model_path, exc)
            loaded = None
        self.artifact = loaded if _is_current_artifact(loaded) else None
        if self.artifact is None:
            logger.warning(
                "No usable forecast model at %s; serving a plain baseline until the next training.",
                model_path,
            )

    def _predict_metric(self, hourly, start, metric, method, model) -> np.ndarray:
        if method == METHOD_XGBOOST and model is not None:
            features = feature_frame(hourly, start)
            preds = np.asarray(model.predict(features[FEATURE_COLUMNS]), dtype=float)
        elif method == METHOD_WEEK_AGO:
            preds = week_ago_forecast(hourly, start, metric)
        else:
            preds = yesterday_forecast(hourly, start, metric)

        fallback = last_known(hourly[metric], start)
        cleaned = []
        for value in preds:
            if np.isfinite(value):
                cleaned.append(max(0.0, float(value)))
            elif np.isfinite(fallback):
                cleaned.append(max(0.0, float(fallback)))
            else:
                cleaned.append(0.0)
        return np.asarray(cleaned, dtype=float)

    def generate_forecast(self, df_historical: pd.DataFrame) -> dict:
        """
        Takes historical DataFrame and returns a 24-hour forecast conforming to the desired JSON schema.
        History should cover at least the last week so seasonal features are available.
        """
        if df_historical is None or df_historical.empty:
            return {"error": "No historical data available to generate forecast."}

        hourly = prepare_hourly(df_historical)
        if hourly.empty:
            return {"error": "No valid historical timestamps available to generate forecast."}

        last_time = hourly.index.max()
        last_ts_str = last_time.strftime("%Y-%m-%dT%H:%M:%SZ")

        if self.artifact is not None:
            energy_method = self.artifact.get("energy_method", METHOD_YESTERDAY)
            carbon_method = self.artifact.get("carbon_method", METHOD_YESTERDAY)
            energy_model = self.artifact.get("energy_model")
            carbon_model = self.artifact.get("carbon_model")
        else:
            energy_method = _fallback_method(hourly, last_time, "energy_draw")
            carbon_method = _fallback_method(hourly, last_time, "carbon_emissions")
            energy_model = None
            carbon_model = None

        energy_preds = self._predict_metric(
            hourly, last_time, "energy_draw", energy_method, energy_model
        )
        carbon_preds = self._predict_metric(
            hourly, last_time, "carbon_emissions", carbon_method, carbon_model
        )

        last_energy = last_known(hourly["energy_draw"], last_time)
        last_carbon = last_known(hourly["carbon_emissions"], last_time)

        device_id = "site_001"
        timezone = "UTC"
        range_start = (last_time - pd.Timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        range_end = (last_time + pd.Timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")

        timeseries = []
        for h in range(-24, 25):
            target_t = last_time + pd.Timedelta(hours=h)
            ts_str = target_t.strftime("%Y-%m-%dT%H:%M:%SZ")

            actual_energy = None
            actual_carbon = None
            if h <= 0 and target_t in hourly.index:
                raw_e = hourly.at[target_t, "energy_draw"]
                raw_c = hourly.at[target_t, "carbon_emissions"]
                if pd.notna(raw_e):
                    actual_energy = round(float(raw_e), 2)
                if pd.notna(raw_c):
                    actual_carbon = round(float(raw_c), 2)

            pred_energy = None
            pred_carbon = None
            if h == 0:
                if actual_energy is not None:
                    pred_energy = actual_energy
                elif np.isfinite(last_energy):
                    pred_energy = round(float(last_energy), 2)
                if actual_carbon is not None:
                    pred_carbon = actual_carbon
                elif np.isfinite(last_carbon):
                    pred_carbon = round(float(last_carbon), 2)
            elif h > 0:
                pred_energy = round(float(energy_preds[h - 1]), 2)
                pred_carbon = round(float(carbon_preds[h - 1]), 2)

            timeseries.append({
                "timestamp": ts_str,
                "energy_draw": {
                    "actual": actual_energy,
                    "predicted": pred_energy,
                },
                "carbon_emissions": {
                    "actual": actual_carbon,
                    "predicted": pred_carbon,
                },
            })

        for ts_entry in timeseries:
            for field in ("energy_draw", "carbon_emissions"):
                if ts_entry[field]["predicted"] is not None and ts_entry[field]["predicted"] < 0:
                    ts_entry[field]["predicted"] = 0.0
                if ts_entry[field]["actual"] is not None and ts_entry[field]["actual"] < 0:
                    ts_entry[field]["actual"] = 0.0

        try:
            from api.config import settings as _settings
            _max_grid = _settings.peak_grid_draw
            _max_carbon = _settings.max_carbon_emissions
        except ImportError:
            _max_grid = float(os.getenv("PEAK_GRID_DRAW", "300.0"))
            _max_carbon = float(os.getenv("MAX_CARBON_EMISSIONS", "60.0"))

        active_alerts = []
        for ts_data in timeseries:
            if ts_data["timestamp"] <= last_ts_str:
                continue
            p_energy = ts_data["energy_draw"]["predicted"]
            if p_energy is not None and p_energy > _max_grid:
                ts_clean = ts_data["timestamp"].replace("-", "").replace(":", "").replace("T", "").replace("Z", "")
                active_alerts.append({
                    "alert_id": f"alt_{ts_clean}",
                    "timestamp": ts_data["timestamp"],
                    "type": "PEAK_GRID_DRAW",
                    "severity": "CRITICAL",
                    "threshold_value": _max_grid,
                    "triggered_value": p_energy,
                    "message": f"Forecast peak grid draw exceeded the {_max_grid} kWh maximum threshold.",
                })
            p_carbon = ts_data["carbon_emissions"]["predicted"]
            if p_carbon is not None and p_carbon > _max_carbon:
                ts_clean = ts_data["timestamp"].replace("-", "").replace(":", "").replace("T", "").replace("Z", "")
                active_alerts.append({
                    "alert_id": f"alt_co2_{ts_clean}",
                    "timestamp": ts_data["timestamp"],
                    "type": "HIGH_CARBON_EMISSIONS",
                    "severity": "CRITICAL",
                    "threshold_value": _max_carbon,
                    "triggered_value": p_carbon,
                    "message": f"Forecast carbon emissions exceeded the {_max_carbon} kgCO2 threshold.",
                })

        return {
            "metadata": {
                "device_or_site_id": device_id,
                "timezone": timezone,
                "range_start": range_start,
                "range_end": range_end,
                "latest_actual": last_ts_str,
                "units": {
                    "energy_draw": "kWh",
                    "carbon_emissions": "kgCO2",
                },
            },
            "timeseries": timeseries,
            "active_alerts": active_alerts,
        }
