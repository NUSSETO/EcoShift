"""Threshold checks for the latest actual hour."""

from api.config import settings
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)


def _to_utc_iso(ts) -> str:
    """Normalize a datetime, pandas Timestamp, or ISO string to UTC ISO-8601 ('...Z')."""
    if ts is None or ts != ts:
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
    alerts = []

    max_carbon = settings.max_carbon_emissions
    max_grid_draw = settings.peak_grid_draw

    timestamp = _to_utc_iso(actual_data_point.get("timestamp"))

    actual_grid = _safe_float(actual_data_point.get("demand_gw"))
    if actual_grid is not None and actual_grid > max_grid_draw:
        alerts.append({
            "alert_id": f"alt_{uuid.uuid4().hex[:8]}",
            "timestamp": timestamp,
            "type": "PEAK_GRID_DRAW",
            "severity": "CRITICAL",
            "threshold_value": max_grid_draw,
            "triggered_value": round(actual_grid, 2),
            "message": f"Demand exceeded the {max_grid_draw} GW limit.",
        })

    actual_carbon = _safe_float(actual_data_point.get("carbon_t"))
    if actual_carbon is not None and actual_carbon > max_carbon:
        alerts.append({
            "alert_id": f"alt_{uuid.uuid4().hex[:8]}",
            "timestamp": timestamp,
            "type": "HIGH_CARBON_EMISSIONS",
            "severity": "CRITICAL",
            "threshold_value": max_carbon,
            "triggered_value": round(actual_carbon, 2),
            "message": f"Carbon emissions exceeded the {max_carbon} t/h limit.",
        })

    return alerts
