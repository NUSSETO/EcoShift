"""
Backend threshold evaluation for the /timeseries endpoint.

Note: The primary alert system runs client-side in App.jsx for instant
reactivity to Settings changes. This module provides server-side alerts
appended to the API response for completeness.

Thresholds are configurable via environment variables:
    PEAK_GRID_DRAW       (default 300.0 kWh)
    MAX_CARBON_EMISSIONS (default 60.0 kgCO2)
"""

from api.config import settings
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)


def _to_utc_iso(ts) -> str:
    """Normalize a datetime, pandas Timestamp, or ISO string to UTC ISO-8601 ('...Z')."""
    if ts is None or ts != ts:  # handles None, float('nan'), and pd.NaT
        logger.warning("Alert received missing or NaN timestamp (%r); falling back to current UTC time", ts)
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(ts, datetime):
        dt = ts
    else:
        raw = str(ts).strip()
        if not raw or raw == "NaT":
            logger.warning("Alert received empty or NaT timestamp (%r); falling back to current UTC time", ts)
            return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            logger.warning("Alert received unparseable timestamp %r; returning raw string with UTC suffix", ts)
            return raw if raw.endswith("Z") else f"{raw}Z"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_float(value) -> Optional[float]:
    """Convert value to a finite float, returning None for missing/NaN/invalid values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def evaluate_thresholds(actual_data_point: dict) -> list:
    """
    Evaluates the actual metrics against configured thresholds to generate alerts.
    """
    alerts = []

    max_carbon = settings.max_carbon_emissions
    max_grid_draw = settings.peak_grid_draw

    timestamp = _to_utc_iso(actual_data_point.get("timestamp"))

    # Energy Draw
    actual_grid = _safe_float(actual_data_point.get("energy_draw_kwh"))

    if actual_grid is not None and actual_grid > max_grid_draw:
        alerts.append({
            "alert_id": f"alt_{uuid.uuid4().hex[:8]}",
            "timestamp": timestamp,
            "type": "PEAK_GRID_DRAW",
            "severity": "CRITICAL",
            "threshold_value": max_grid_draw,
            "triggered_value": round(actual_grid, 2),
            "message": f"Peak grid draw exceeded the {max_grid_draw} kWh maximum threshold."
        })

    # Carbon Emissions
    actual_carbon = _safe_float(actual_data_point.get("carbon_emissions_kg"))
    if actual_carbon is not None and actual_carbon > max_carbon:
        alerts.append({
            "alert_id": f"alt_{uuid.uuid4().hex[:8]}",
            "timestamp": timestamp,
            "type": "HIGH_CARBON_EMISSIONS",
            "severity": "CRITICAL",
            "threshold_value": max_carbon,
            "triggered_value": round(actual_carbon, 2),
            "message": f"Carbon emissions exceeded the {max_carbon} kgCO2 threshold."
        })

    return alerts
