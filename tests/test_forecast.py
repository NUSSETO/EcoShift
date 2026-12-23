import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import joblib
import numpy as np
import pandas as pd
import pytest
from sklearn.multioutput import MultiOutputRegressor
from xgboost import XGBRegressor

os.environ["DISABLE_BACKGROUND_REFRESH"] = "true"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend")))
import api.main as api_main
from api.main import _forecast_accuracy_payload, app, clear_forecast_cache, get_forecaster
from fastapi.testclient import TestClient
from ml.features import build_training_table, feature_frame, prepare_hourly
from ml import train_model
from ml.ml_forecast import EnergyForecaster, _fallback_method

ROOT = Path(__file__).resolve().parent.parent
MODEL_FILE = ROOT / "backend" / "ml" / "forecaster_gw.pkl"
METRICS_FILE = ROOT / "backend" / "ml" / "model_metrics.json"
client = TestClient(app)


def _history_frame(hours=24 * 10, missing_carbon=False):
    idx = pd.date_range("2026-12-01T00:00:00Z", periods=hours, freq="1h")
    energy = 30.0 + 4.0 * np.sin(np.arange(hours) * 2 * np.pi / 24.0)
    carbon = 3000.0 + 400.0 * np.sin(np.arange(hours) * 2 * np.pi / 24.0)
    df = pd.DataFrame(
        {"demand_gw": energy, "carbon_t": carbon},
        index=idx,
    )
    df.index.name = "timestamp"
    if missing_carbon:
        df.iloc[-30:, df.columns.get_loc("carbon_t")] = np.nan
    return df.reset_index()


def _future_predictions(result):
    latest = result["metadata"]["latest_actual"]
    return [
        (
            row["timestamp"],
            row["energy_draw"]["predicted"],
            row["carbon_emissions"]["predicted"],
        )
        for row in result["timeseries"]
        if row["timestamp"] > latest
    ]


def test_features_ignore_values_after_start():
    history = _history_frame()
    start = pd.to_datetime(history["timestamp"].iloc[-25], utc=True)
    known = history[history["timestamp"] <= start].copy()
    hourly = prepare_hourly(known)
    before = feature_frame(hourly, start)

    leaked = history.copy()
    leaked.loc[leaked["timestamp"] > start, "demand_gw"] = 9999.0
    leaked.loc[leaked["timestamp"] > start, "carbon_t"] = 9999.0
    after = feature_frame(prepare_hourly(leaked), start)
    pd.testing.assert_frame_equal(before, after)


def test_chosen_method_is_not_worse_than_yesterday_baseline():
    if not METRICS_FILE.exists():
        pytest.skip("model_metrics.json is missing.")
    metrics = json.loads(METRICS_FILE.read_text())
    if metrics.get("horizon_hours") != 24:
        pytest.skip("Metrics are still in the old one-hour-ahead format.")
    energy_mae = metrics.get("energy", {}).get("mae")
    # Old-scale metrics used hundreds of kWh; GW errors stay well below 10.
    if energy_mae is not None and energy_mae > 10:
        pytest.skip("Metrics are still from the old scale.")
    for key in ("energy", "carbon"):
        block = metrics[key]
        assert block["mae"] <= block["baseline_mae"] + 1e-9
        assert block["method"] in {
            "xgboost",
            "same_hour_yesterday",
            "same_hour_week_ago",
        }


def test_forecast_survives_missing_carbon_hours():
    df = _history_frame(missing_carbon=True)
    model_path = MODEL_FILE if MODEL_FILE.exists() else "no such file"
    result = EnergyForecaster(str(model_path)).generate_forecast(df)
    assert "error" not in result
    json.dumps(result, allow_nan=False)

    latest = result["metadata"]["latest_actual"]
    past = [row for row in result["timeseries"] if row["timestamp"] <= latest]
    future = [row for row in result["timeseries"] if row["timestamp"] > latest]
    assert len(past) == 25
    assert all(row["carbon_emissions"]["actual"] is None for row in past)
    assert all(row["carbon_emissions"]["actual"] is None for row in future)
    assert all(row["energy_draw"]["predicted"] is not None for row in future)
    assert all(row["carbon_emissions"]["predicted"] is not None for row in future)
    assert len(future) == 24
    assert result["metadata"]["units"]["energy_draw"] == "GW"
    assert "device_or_site_id" not in result["metadata"]


def test_old_format_model_falls_back_without_crashing(tmp_path):
    old_model = MultiOutputRegressor(
        XGBRegressor(n_estimators=2, max_depth=2, random_state=0, n_jobs=1)
    )
    rng = np.random.default_rng(0)
    old_model.fit(rng.normal(size=(20, 17)), rng.normal(size=(20, 2)))
    old_path = tmp_path / "forecaster_gw.pkl"
    joblib.dump(old_model, old_path)

    df = _history_frame()
    result = EnergyForecaster(str(old_path)).generate_forecast(df)
    assert "error" not in result
    future = _future_predictions(result)
    assert len(future) == 24
    assert all(energy is not None and carbon is not None for _, energy, carbon in future)

    energies = [energy for _, energy, _ in future]
    assert max(energies) - min(energies) > 1.0


def test_timeseries_reports_the_numbers_stored_with_the_model(monkeypatch, tmp_path):
    if not api_main.HISTORICAL_FILE.exists():
        idx = pd.date_range("2026-12-01T00:00:00Z", periods=24 * 20, freq="1h")
        hours = np.arange(len(idx))
        frame = pd.DataFrame(
            {
                "demand_gw": 30.0 + 3.0 * np.sin(hours * 2 * np.pi / 24.0),
                "carbon_t": 2400.0,
            },
            index=idx,
        )
        frame.index.name = "timestamp"
        path = tmp_path / "demand.parquet"
        frame.to_parquet(path)
        monkeypatch.setattr(api_main, "HISTORICAL_FILE", path)
    block = {"mae": 1.6, "baseline_mae": 1.9, "method": "same_hour_week_ago", "rmse": 2.0}
    served = EnergyForecaster("no such file")
    served.artifact = {
        "version": 2, "energy_method": "same_hour_week_ago", "carbon_method": "same_hour_yesterday",
        "metrics": {"horizon_hours": 24, "backtest_starts": 5, "backtest_days": 2,
                    "energy": block, "carbon": {**block, "mae": None}},
    }
    monkeypatch.setattr(api_main, "get_forecaster", lambda: served)
    clear_forecast_cache()
    try:
        response = client.get("/api/v1/metrics/timeseries?range=24H")
        if response.status_code == 503:
            pytest.skip("No historical data here.")  # new GW files are created on first ingest
        assert response.json()["metadata"]["forecast_accuracy"] == {
            "energy": {"mae": 1.6, "baseline_mae": 1.9, "method": "same_hour_week_ago"},
            "carbon": None,
            "horizon_hours": 24, "backtest_starts": 5, "backtest_days": 2,
        }
    finally:
        clear_forecast_cache()


@pytest.mark.parametrize("content", [None, b"not a model"])
def test_missing_or_broken_model_file_still_forecasts_and_asks_for_training(
        tmp_path, monkeypatch, content):
    path = tmp_path / "forecaster_gw.pkl"
    if content:
        path.write_bytes(content)
    broken = EnergyForecaster(str(path))
    assert len(_future_predictions(broken.generate_forecast(_history_frame()))) == 24
    assert _forecast_accuracy_payload(broken) is None
    monkeypatch.setattr(api_main, "get_forecaster", lambda: broken)
    assert api_main.model_needs_training()


def test_a_model_is_trained_again_after_a_week(monkeypatch, tmp_path):
    path = tmp_path / "forecaster_gw.pkl"
    path.write_bytes(b"x")
    monkeypatch.setattr(api_main, "MODEL_FILE", path)
    monkeypatch.setattr(api_main, "get_forecaster", lambda: MagicMock(artifact={}))
    assert not api_main.model_needs_training()
    old = path.stat().st_mtime - 8 * 86400
    os.utime(path, (old, old))
    assert api_main.model_needs_training()


def test_first_start_trains_a_model(monkeypatch):
    scripts = []

    async def fake_run_subprocess(script, _backend_dir, timeout=600.0):
        scripts.append(script)
        return True

    monkeypatch.setattr(api_main, "_refresh_lock", asyncio.Lock())
    monkeypatch.setattr(api_main, "latest_observation_time", lambda: None)
    monkeypatch.setattr(api_main, "run_subprocess", fake_run_subprocess)
    monkeypatch.setattr(api_main, "get_forecaster", lambda: None)
    assert asyncio.run(api_main.perform_data_refresh())
    assert scripts == ["data/data_ingest.py", "ml/train_model.py"]


def test_a_slow_request_cannot_put_old_data_back_in_the_cache(monkeypatch, tmp_path):
    if not api_main.HISTORICAL_FILE.exists():
        idx = pd.date_range("2026-12-01T00:00:00Z", periods=24 * 20, freq="1h")
        frame = pd.DataFrame({"demand_gw": 30.0, "carbon_t": 2400.0}, index=idx)
        frame.index.name = "timestamp"
        path = tmp_path / "demand.parquet"
        frame.to_parquet(path)
        monkeypatch.setattr(api_main, "HISTORICAL_FILE", path)
    model = get_forecaster() or EnergyForecaster("no such file")

    class Slow:
        artifact = model.artifact

        def generate_forecast(self, frame):
            clear_forecast_cache()
            return model.generate_forecast(frame)

    monkeypatch.setattr(api_main, "get_forecaster", Slow)
    clear_forecast_cache()
    assert api_main._get_timeseries_data("24H")["timeseries"]
    assert api_main._forecast_cache["data"] == {}


def test_the_plain_fallback_finds_a_weekly_pattern():
    index = pd.date_range("2026-11-01", periods=24 * 16, freq="1h", tz="UTC")
    level = np.where(index.dayofweek < 5, 32.0, 22.0) + 4 * np.sin(index.hour * np.pi / 12)
    hourly = pd.DataFrame({"energy_draw": level, "carbon_emissions": level * 80}, index=index)
    assert _fallback_method(hourly, index[-1], "energy_draw") == "same_hour_week_ago"


def test_the_backtest_serves_a_plain_method_when_it_wins():
    hourly = prepare_hourly(_history_frame(hours=24 * 12))
    result = train_model.run_backtest(hourly, build_training_table(hourly))
    for key in ("energy", "carbon"):
        assert result["metrics"][key]["method"] != "xgboost"
        assert result["metrics"][key]["chosen"]["mae"] == pytest.approx(0, abs=1e-9)
        assert result["metrics"][key]["scores"]["xgboost"]["mae"] > 0


def test_a_model_judged_on_fewer_hours_is_not_chosen():
    assert train_model._choose_method({
        "xgboost": {"mae": 1.0, "n": 24},
        "same_hour_yesterday": {"mae": 5.0, "n": 48},
        "same_hour_week_ago": {"mae": 6.0, "n": 48},
    }) == "same_hour_yesterday"


def test_training_without_any_carbon_reading_writes_valid_files(tmp_path, monkeypatch):
    (tmp_path / "ml").mkdir()
    (tmp_path / "data").mkdir()
    frame = _history_frame(hours=24 * 12).set_index("timestamp")
    frame["carbon_t"] = np.nan
    frame.to_parquet(tmp_path / "data" / "demand.parquet")
    monkeypatch.setattr(train_model, "_ML_DIR", tmp_path / "ml")
    train_model.main()

    def refuse(constant):
        raise AssertionError(f"{constant} is not valid JSON")

    metrics = json.loads((tmp_path / "ml" / "model_metrics.json").read_text(), parse_constant=refuse)
    assert metrics["carbon"]["mae"] is None
    served = EnergyForecaster(str(tmp_path / "ml" / "forecaster_gw.pkl"))
    accuracy = _forecast_accuracy_payload(served)
    assert accuracy["carbon"] is None and accuracy["energy"]["mae"] is not None
    json.dumps(served.generate_forecast(frame.reset_index()), allow_nan=False)


def test_training_rows_ignore_values_after_the_cutoff():
    clean = prepare_hourly(_history_frame())
    cutoff = clean.index[-30]
    spoiled = clean.copy()
    spoiled.loc[spoiled.index > cutoff] = 1e6
    before, after = (
        table[table["target_time"] <= cutoff]
        for table in (build_training_table(clean), build_training_table(spoiled))
    )
    assert len(before) > 0
    pd.testing.assert_frame_equal(before, after)
