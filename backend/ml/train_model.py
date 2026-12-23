"""
Train a 24-hour-ahead energy and carbon forecast.

Features come from features.py and use only observations known at each
forecast start. A rolling-origin backtest then picks, separately for energy
and carbon, the method with the lowest 24-hour MAE among XGBoost, same hour
yesterday, and same hour one week ago.
"""

import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from xgboost import XGBRegressor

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
    build_training_table,
    feature_frame,
    prepare_hourly,
    week_ago_forecast,
    yesterday_forecast,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

ARTIFACT_VERSION = 2
BACKTEST_STEP_HOURS = 12
MIN_BACKTEST_DAYS = 7
TARGET_BACKTEST_DAYS = 14


def _xgb_model() -> XGBRegressor:
    return XGBRegressor(
        n_estimators=200,
        max_depth=4,
        learning_rate=0.05,
        subsample=0.8,
        colsample_bytree=0.8,
        random_state=42,
        # Training runs beside the web server, so leave it half of the processor.
        n_jobs=max(1, (os.cpu_count() or 2) // 2),
    )


def _fit_metric_model(table: pd.DataFrame, target_col: str):
    usable = table[np.isfinite(table[target_col].to_numpy(dtype=float))]
    if len(usable) < 24:
        return None
    model = _xgb_model()
    model.fit(usable[FEATURE_COLUMNS], usable[target_col].to_numpy(dtype=float))
    return model


def _safe_r2(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    if len(y_true) < 2 or np.allclose(y_true, y_true[0]):
        return 0.0
    return float(r2_score(y_true, y_pred))


def _score(y_true: list, y_pred: list) -> dict:
    actual = np.asarray(y_true, dtype=float)
    pred = np.asarray(y_pred, dtype=float)
    mask = np.isfinite(actual) & np.isfinite(pred)
    actual = actual[mask]
    pred = pred[mask]
    if len(actual) == 0:
        return {"mae": float("nan"), "rmse": float("nan"), "r2": float("nan"), "n": 0}
    return {
        "mae": float(mean_absolute_error(actual, pred)),
        "rmse": float(np.sqrt(mean_squared_error(actual, pred))),
        "r2": _safe_r2(actual, pred),
        "n": int(len(actual)),
    }


def _choose_method(scores: dict) -> str:
    ranked = []
    hours = max(stats["n"] for stats in scores.values())
    for method, stats in scores.items():
        mae = stats.get("mae")
        if mae is None or not np.isfinite(mae):
            continue
        if stats["n"] < hours:  # not judged on the same hours as the others
            continue
        ranked.append((mae, method))
    if not ranked:
        return METHOD_YESTERDAY
    ranked.sort(key=lambda item: (item[0], item[1] != METHOD_YESTERDAY, item[1]))
    return ranked[0][1]


def _backtest_starts(hourly: pd.DataFrame) -> list:
    last = hourly.index.max()
    # A week of lags, plus a day of targets to train on
    first_possible = hourly.index.min() + pd.Timedelta(hours=WEEK_HOURS + HORIZON_HOURS)
    last_start = last - pd.Timedelta(hours=HORIZON_HOURS)
    available_days = max(0, int((last_start - first_possible).total_seconds() // 86400))
    days = min(TARGET_BACKTEST_DAYS, available_days)
    if days < MIN_BACKTEST_DAYS:
        days = available_days
    window_start = last_start - pd.Timedelta(days=days)
    window_start = max(window_start, first_possible)

    starts = []
    t = window_start
    while t <= last_start:
        starts.append(t)
        t += pd.Timedelta(hours=BACKTEST_STEP_HOURS)
    return starts


def _predict_methods(hourly, origin, energy_model, carbon_model):
    features = feature_frame(hourly, origin)
    untrained = np.full(HORIZON_HOURS, np.nan)
    energy_xgb = (
        energy_model.predict(features[FEATURE_COLUMNS]) if energy_model is not None else untrained
    )
    carbon_xgb = (
        carbon_model.predict(features[FEATURE_COLUMNS]) if carbon_model is not None else untrained
    )
    return {
        "energy_draw": {
            METHOD_XGBOOST: np.asarray(energy_xgb, dtype=float),
            METHOD_YESTERDAY: yesterday_forecast(hourly, origin, "energy_draw"),
            METHOD_WEEK_AGO: week_ago_forecast(hourly, origin, "energy_draw"),
        },
        "carbon_emissions": {
            METHOD_XGBOOST: np.asarray(carbon_xgb, dtype=float),
            METHOD_YESTERDAY: yesterday_forecast(hourly, origin, "carbon_emissions"),
            METHOD_WEEK_AGO: week_ago_forecast(hourly, origin, "carbon_emissions"),
        },
    }


def run_backtest(hourly: pd.DataFrame, table: pd.DataFrame) -> dict:
    starts = _backtest_starts(hourly)
    if len(starts) < 2:
        raise RuntimeError("Not enough history for a rolling-origin backtest.")

    collected = {
        "energy_draw": {METHOD_XGBOOST: ([], []), METHOD_YESTERDAY: ([], []), METHOD_WEEK_AGO: ([], [])},
        "carbon_emissions": {METHOD_XGBOOST: ([], []), METHOD_YESTERDAY: ([], []), METHOD_WEEK_AGO: ([], [])},
    }

    for i, origin in enumerate(starts, start=1):
        train_rows = table[table["target_time"] <= origin]
        energy_model = _fit_metric_model(train_rows, "energy_draw")
        carbon_model = _fit_metric_model(train_rows, "carbon_emissions")
        preds = _predict_methods(hourly, origin, energy_model, carbon_model)
        logger.info("Backtest start %d/%d at %s", i, len(starts), origin)

        for h in range(1, HORIZON_HOURS + 1):
            target = origin + pd.Timedelta(hours=h)
            for metric in ("energy_draw", "carbon_emissions"):
                actual = hourly.at[target, metric] if target in hourly.index else np.nan
                if not np.isfinite(actual):
                    continue
                for method, values in preds[metric].items():
                    collected[metric][method][0].append(float(actual))
                    collected[metric][method][1].append(float(values[h - 1]))

    summary = {"starts": starts, "metrics": {}}
    for metric, key in (("energy_draw", "energy"), ("carbon_emissions", "carbon")):
        method_scores = {
            method: _score(pair[0], pair[1]) for method, pair in collected[metric].items()
        }
        chosen = _choose_method(method_scores)
        summary["metrics"][key] = {
            "method": chosen,
            "scores": method_scores,
            "chosen": method_scores[chosen],
            "baseline_mae": method_scores[METHOD_YESTERDAY]["mae"],
        }
        logger.info(
            "%s backtest MAE: xgboost=%.2f yesterday=%.2f week_ago=%.2f -> %s",
            key,
            method_scores[METHOD_XGBOOST]["mae"],
            method_scores[METHOD_YESTERDAY]["mae"],
            method_scores[METHOD_WEEK_AGO]["mae"],
            chosen,
        )
    return summary


def _without_nan(value):
    """NaN is not valid JSON: a metric nobody could score becomes null."""
    if isinstance(value, dict):
        return {key: _without_nan(item) for key, item in value.items()}
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _atomic_write_json(path: Path, payload: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".json.tmp")
    os.close(fd)
    try:
        with open(tmp_name, "w") as handle:
            json.dump(payload, handle, indent=2, allow_nan=False)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def _atomic_write_model(path: Path, payload: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".pkl.tmp")
    os.close(fd)
    try:
        joblib.dump(payload, tmp_name)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def main():
    data_file = _ML_DIR.parent / "data" / "historical_data.parquet"
    logger.info("Loading data from %s...", data_file)
    if not data_file.exists():
        logger.error("Data file not found at %s. Please run data ingest first.", data_file)
        sys.exit(1)

    hourly = prepare_hourly(pd.read_parquet(data_file))
    if hourly.empty or hourly["energy_draw"].notna().sum() <= WEEK_HOURS + 3 * HORIZON_HOURS:
        logger.error("Insufficient hourly history to train a 24-hour forecast.")
        sys.exit(1)

    logger.info("Building shared 24-hour-ahead training rows...")
    table = build_training_table(hourly)
    if table.empty:
        logger.error("No training rows after feature engineering.")
        sys.exit(1)

    logger.info("Running rolling-origin backtest...")
    backtest = run_backtest(hourly, table)

    energy_method = backtest["metrics"]["energy"]["method"]
    carbon_method = backtest["metrics"]["carbon"]["method"]
    energy_model = _fit_metric_model(table, "energy_draw") if energy_method == METHOD_XGBOOST else None
    carbon_model = _fit_metric_model(table, "carbon_emissions") if carbon_method == METHOD_XGBOOST else None

    starts = backtest["starts"]
    backtest_days = max(1, int((starts[-1] - starts[0]).total_seconds() // 86400))
    metrics = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "horizon_hours": HORIZON_HOURS,
        "backtest_starts": len(starts),
        "backtest_days": backtest_days,
        "energy": {
            "mae": backtest["metrics"]["energy"]["chosen"]["mae"],
            "rmse": backtest["metrics"]["energy"]["chosen"]["rmse"],
            "r2": backtest["metrics"]["energy"]["chosen"]["r2"],
            "method": energy_method,
            "baseline_mae": backtest["metrics"]["energy"]["baseline_mae"],
        },
        "carbon": {
            "mae": backtest["metrics"]["carbon"]["chosen"]["mae"],
            "rmse": backtest["metrics"]["carbon"]["chosen"]["rmse"],
            "r2": backtest["metrics"]["carbon"]["chosen"]["r2"],
            "method": carbon_method,
            "baseline_mae": backtest["metrics"]["carbon"]["baseline_mae"],
        },
        "backtest_table": {
            "energy": {
                method: backtest["metrics"]["energy"]["scores"][method]["mae"]
                for method in (METHOD_XGBOOST, METHOD_YESTERDAY, METHOD_WEEK_AGO)
            },
            "carbon": {
                method: backtest["metrics"]["carbon"]["scores"][method]["mae"]
                for method in (METHOD_XGBOOST, METHOD_YESTERDAY, METHOD_WEEK_AGO)
            },
        },
    }

    metrics = _without_nan(metrics)
    artifact = {
        "version": ARTIFACT_VERSION,
        "metrics": metrics,
        "feature_columns": FEATURE_COLUMNS,
        "horizon_hours": HORIZON_HOURS,
        "energy_method": energy_method,
        "carbon_method": carbon_method,
        "energy_model": energy_model,
        "carbon_model": carbon_model,
    }

    metrics_file = _ML_DIR / "model_metrics.json"
    model_file = _ML_DIR / "forecaster.pkl"
    _atomic_write_model(model_file, artifact)
    _atomic_write_json(metrics_file, metrics)
    logger.info("Saved honest 24-hour metrics to %s", metrics_file.name)
    logger.info("Saved model artifact to %s", model_file.name)
    logger.info(
        "Chosen methods: energy=%s (MAE %s), carbon=%s (MAE %s)",
        energy_method,
        metrics["energy"]["mae"],
        carbon_method,
        metrics["carbon"]["mae"],
    )


if __name__ == "__main__":
    main()
