import asyncio
import concurrent.futures
import csv
import io
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

os.environ["DISABLE_BACKGROUND_REFRESH"] = "true"

# Add backend directory to path so we can import api modules
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend")))
from api import main as api_main
from api.alerting import evaluate_thresholds
from api.config import Settings, settings
from api.main import _get_timeseries_data, app, clear_forecast_cache, get_forecaster
from data import data_ingest
from ml.ml_forecast import EnergyForecaster

client = TestClient(app)


@pytest.fixture(autouse=True)
def _ensure_gw_series(tmp_path, monkeypatch):
    """Use a GW-scale series when the new data or model files are not on disk yet."""
    if api_main.HISTORICAL_FILE.exists() and api_main.MODEL_FILE.exists():
        yield
        return
    idx = pd.date_range("2026-12-01T00:00:00Z", periods=24 * 20, freq="1h")
    hours = np.arange(len(idx))
    frame = pd.DataFrame(
        {
            "demand_gw": 30.0 + 3.0 * np.sin(hours * 2 * np.pi / 24.0),
            "carbon_t": 2400.0 + 200.0 * np.sin(hours * 2 * np.pi / 24.0),
        },
        index=idx,
    )
    frame.index.name = "timestamp"
    path = tmp_path / "api_series.parquet"
    frame.to_parquet(path)
    monkeypatch.setattr(api_main, "HISTORICAL_FILE", path)
    fallback = EnergyForecaster("no such file")
    monkeypatch.setattr(api_main, "get_forecaster", lambda: fallback)
    clear_forecast_cache()
    yield
    clear_forecast_cache()


def test_health_endpoint():
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    for key in (
        "status",
        "data_available",
        "model_loaded",
        "last_refresh_at",
        "last_refresh_error",
        "model_metrics",
    ):
        assert key in body
    assert body["status"] == "ok"


def _skip_without_live_data(response=None):
    if not api_main.HISTORICAL_FILE.exists() or api_main.get_forecaster() is None:
        pytest.skip("No demand data or model here.")
    if response is not None and response.status_code == 503:
        pytest.skip("Timeseries is not available yet.")


def test_metrics_timeseries_schema():
    _skip_without_live_data()
    response = client.get("/api/v1/metrics/timeseries")
    _skip_without_live_data(response)
    assert response.status_code == 200
    data = response.json()

    if "error" in data:
        pytest.skip(f"Model not trained yet: {data['error']}. Please run train_model.py first.")

    # 1. Metadata Checks
    assert "metadata" in data
    metadata = data["metadata"]
    assert "device_or_site_id" not in metadata
    assert "timezone" in metadata
    assert "range_start" in metadata
    assert "range_end" in metadata
    assert "latest_actual" in metadata
    assert "data_refresh_in_progress" in metadata
    assert isinstance(metadata["data_refresh_in_progress"], bool)
    assert metadata["range_start"] < metadata["range_end"]
    assert "units" in metadata
    assert metadata["units"].get("energy_draw") == "GW"
    assert metadata["units"].get("carbon_emissions") == "tCO2/h"

    # 2. Timeseries Checks
    assert "timeseries" in data
    timeseries = data["timeseries"]
    assert len(timeseries) > 0

    # Anchor forecast boundary to the latest actual timestamp (not wall-clock
    # time, since demand.parquet may lag or be an older local snapshot).
    actual_times = [
        datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
        for entry in timeseries
        if entry["energy_draw"].get("actual") is not None
        or entry["carbon_emissions"].get("actual") is not None
    ]
    assert len(actual_times) > 0
    latest_actual_time = max(actual_times)
    future_count = 0

    for entry in timeseries:
        assert "timestamp" in entry
        timestamp_str = entry["timestamp"]
        assert timestamp_str.endswith("Z")

        entry_time = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
        is_future = entry_time > latest_actual_time

        assert "energy_draw" in entry
        assert "carbon_emissions" in entry

        energy = entry["energy_draw"]
        carbon = entry["carbon_emissions"]

        if energy.get("predicted") is not None:
            assert isinstance(energy.get("predicted"), (float, int))
        if carbon.get("predicted") is not None:
            assert isinstance(carbon.get("predicted"), (float, int))

        if is_future:
            future_count += 1
            assert energy.get("actual") is None, (
                f"Expected energy actual to be None for future timestamp {timestamp_str}, got {energy.get('actual')}"
            )
            assert carbon.get("actual") is None, (
                f"Expected carbon actual to be None for future timestamp {timestamp_str}, got {carbon.get('actual')}"
            )
            assert energy.get("predicted") is not None
            assert carbon.get("predicted") is not None
        else:
            if energy.get("actual") is not None:
                assert isinstance(energy.get("actual"), (float, int))
            if carbon.get("actual") is not None:
                assert isinstance(carbon.get("actual"), (float, int))

    assert future_count == 24

    # 3. Active Alerts Checks
    assert "active_alerts" in data
    for alert in data["active_alerts"]:
        assert "alert_id" in alert
        assert "timestamp" in alert
        assert "type" in alert
        assert "severity" in alert
        assert alert["severity"] in ["WARNING", "CRITICAL", "INFO"]
        assert "threshold_value" in alert
        assert "triggered_value" in alert
        assert "message" in alert


@pytest.mark.parametrize("range_param", ["24H", "7D", "MTD"])
def test_metrics_timeseries_valid_ranges(range_param):
    _skip_without_live_data()
    response = client.get(f"/api/v1/metrics/timeseries?range={range_param}")
    _skip_without_live_data(response)
    assert response.status_code == 200
    body = response.json()
    assert len(body["timeseries"]) > 0
    assert body["metadata"]["range_start"] <= body["metadata"]["range_end"]


def test_metrics_timeseries_invalid_range_rejected():
    response = client.get("/api/v1/metrics/timeseries?range=INVALID")
    assert response.status_code == 400
    body = response.json()
    assert "error" in body and "detail" in body and "timestamp" in body


@pytest.mark.parametrize("report_type", ["timeseries", "summary", "forecast", "alerts"])
def test_report_generation_types(report_type):
    _skip_without_live_data()
    response = client.get(
        f"/api/v1/metrics/report?type={report_type}&range=24H",
        headers={"Origin": "http://localhost:5173"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="EcoShift_')
    assert disposition.endswith('.csv"')
    assert "Content-Disposition" in response.headers.get("access-control-expose-headers", "")
    assert response.text.startswith("\ufeff")


def test_report_invalid_type_and_range():
    bad_type = client.get("/api/v1/metrics/report?type=bogus")
    assert bad_type.status_code == 400

    bad_range = client.get("/api/v1/metrics/report?type=timeseries&range=24H%0d%0aX-Injected:1")
    assert bad_range.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        "energy_threshold=-1",
        "carbon_threshold=-0.5",
        "energy_threshold=nan",
        "carbon_threshold=inf",
    ],
)
def test_report_invalid_thresholds_rejected(query):
    response = client.get(f"/api/v1/metrics/report?type=alerts&range=24H&{query}")
    assert response.status_code == 400
    body = response.json()
    assert "error" in body and "detail" in body


def test_report_alerts_uses_settings_defaults_and_custom_overrides(monkeypatch):
    sample = {
        "timeseries": [
            {
                "timestamp": "2026-03-10T10:00:00Z",
                "energy_draw": {"actual": 32.0, "predicted": None},
                "carbon_emissions": {"actual": 4000.0, "predicted": None},
            },
            {
                "timestamp": "2026-03-10T11:00:00Z",
                "energy_draw": {"actual": 42.0, "predicted": 41.5},
                "carbon_emissions": {"actual": 7000.0, "predicted": 6800.0},
            },
            {
                "timestamp": "2026-03-10T12:00:00Z",
                "energy_draw": {"actual": None, "predicted": 45.0},
                "carbon_emissions": {"actual": None, "predicted": 7200.0},
            },
        ]
    }
    monkeypatch.setattr(api_main, "_get_timeseries_data", lambda _range: sample)
    monkeypatch.setattr(settings, "peak_grid_draw", 30.0)
    monkeypatch.setattr(settings, "max_carbon_emissions", 5000.0)

    # Omitted query params must pick up settings defaults (30 / 5000)
    default_resp = client.get("/api/v1/metrics/report?type=alerts&range=24H")
    assert default_resp.status_code == 200
    rows = list(csv.reader(io.StringIO(default_resp.text.lstrip("\ufeff"))))
    assert rows[0][0] == "Timestamp"
    # 2 demand breaches (32, 42 > 30) + 1 carbon breach (7000 > 5000); future row ignored
    assert len(rows) == 4
    assert rows[1][1] == "PEAK_GRID_DRAW" and rows[1][4] == "30.0"

    custom_resp = client.get(
        "/api/v1/metrics/report?type=alerts&range=24H&energy_threshold=40&carbon_threshold=8000"
    )
    assert custom_resp.status_code == 200
    custom_rows = list(csv.reader(io.StringIO(custom_resp.text.lstrip("\ufeff"))))
    assert len(custom_rows) == 2
    assert custom_rows[1][0] == "2026-03-10T11:00:00Z"
    assert custom_rows[1][1] == "PEAK_GRID_DRAW"


def test_report_summary_and_forecast_csv_contents(monkeypatch):
    sample = {
        "timeseries": [
            {
                "timestamp": "2026-03-10T10:00:00Z",
                "energy_draw": {"actual": 20.0, "predicted": None},
                "carbon_emissions": {"actual": 2000.0, "predicted": None},
            },
            {
                "timestamp": "2026-03-10T11:00:00Z",
                "energy_draw": {"actual": 30.0, "predicted": 29.5},
                "carbon_emissions": {"actual": 3000.0, "predicted": 2900.0},
            },
            {
                "timestamp": "2026-03-10T12:00:00Z",
                "energy_draw": {"actual": None, "predicted": 31.0},
                "carbon_emissions": {"actual": None, "predicted": 3100.0},
            },
        ]
    }
    monkeypatch.setattr(api_main, "_get_timeseries_data", lambda _range: sample)

    summary_resp = client.get("/api/v1/metrics/report?type=summary&range=7D")
    assert summary_resp.status_code == 200
    summary_rows = list(csv.reader(io.StringIO(summary_resp.text.lstrip("\ufeff"))))
    assert summary_rows[0][:2] == ["Date", "Demand Hours"]
    assert summary_rows[1] == ["2026-03-10", "2", "50.0", "30.0", "25.0", "2", "5000.0", "3000.0", "2500.0"]

    forecast_resp = client.get("/api/v1/metrics/report?type=forecast")
    assert forecast_resp.status_code == 200
    forecast_rows = list(csv.reader(io.StringIO(forecast_resp.text.lstrip("\ufeff"))))
    assert len(forecast_rows) == 2
    assert forecast_rows[1] == ["2026-03-10T12:00:00Z", "31.0", "3100.0"]


def test_report_summary_ignores_nan_and_forecast_excludes_partial_actual(monkeypatch):
    sample = {
        "timeseries": [
            {
                "timestamp": "2026-03-10T10:00:00Z",
                "energy_draw": {"actual": 20.0, "predicted": None},
                "carbon_emissions": {"actual": float("nan"), "predicted": None},
            },
            {
                "timestamp": "2026-03-10T11:00:00Z",
                "energy_draw": {"actual": None, "predicted": 29.5},
                "carbon_emissions": {"actual": 3000.0, "predicted": 3000.0},
            },
            {
                "timestamp": "2026-03-10T12:00:00Z",
                "energy_draw": {"actual": None, "predicted": 31.0},
                "carbon_emissions": {"actual": None, "predicted": 3100.0},
            },
        ]
    }
    monkeypatch.setattr(api_main, "_get_timeseries_data", lambda _range: sample)

    summary_resp = client.get("/api/v1/metrics/report?type=summary&range=7D")
    assert summary_resp.status_code == 200
    summary_rows = list(csv.reader(io.StringIO(summary_resp.text.lstrip("\ufeff"))))
    # Each metric counts only its own finite hours; NaN carbon is excluded so avg carbon is 60.0, not nan
    assert summary_rows[1] == ["2026-03-10", "1", "20.0", "20.0", "20.0", "1", "3000.0", "3000.0", "3000.0"]

    forecast_resp = client.get("/api/v1/metrics/report?type=forecast")
    assert forecast_resp.status_code == 200
    forecast_rows = list(csv.reader(io.StringIO(forecast_resp.text.lstrip("\ufeff"))))
    # Partial actual at 11:00Z (carbon actual present, energy None) must NOT appear as a forecast row
    assert len(forecast_rows) == 2
    assert forecast_rows[1] == ["2026-03-10T12:00:00Z", "31.0", "3100.0"]


def test_global_exception_handler_redacts_internal_details(monkeypatch):
    def boom(_range):
        raise RuntimeError("secret-db-path:/var/private/internal")

    monkeypatch.setattr(api_main, "_get_timeseries_data", boom)
    no_raise_client = TestClient(app, raise_server_exceptions=False)
    response = no_raise_client.get("/api/v1/metrics/timeseries?range=24H")
    assert response.status_code == 500
    body = response.json()
    assert body["error"] == "Internal Server Error"
    assert "secret-db-path" not in body["detail"]
    assert "timestamp" in body


def test_settings_defaults_and_env_overrides(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", " https://a.example.com , , https://b.example.com ")
    monkeypatch.setenv("PEAK_GRID_DRAW", "450.5")
    monkeypatch.setenv("MAX_CARBON_EMISSIONS", "85.25")
    monkeypatch.setenv("CACHE_TTL_SECONDS", "120")
    monkeypatch.setenv("DISABLE_BACKGROUND_REFRESH", "true")

    cfg = Settings(_env_file=None)
    assert cfg.cors_origins == ["https://a.example.com", "https://b.example.com"]
    assert cfg.peak_grid_draw == 450.5
    assert cfg.max_carbon_emissions == 85.25
    assert cfg.cache_ttl_seconds == 120
    assert cfg.disable_background_refresh is True
    assert cfg.refresh_interval_seconds == 900
    assert cfg.refresh_retry_seconds == 300


def test_alerting_below_and_above_thresholds(monkeypatch):
    monkeypatch.setattr(settings, "peak_grid_draw", 40.0)
    monkeypatch.setattr(settings, "max_carbon_emissions", 6000.0)

    assert evaluate_thresholds({
        "timestamp": "2026-03-10T12:00:00Z",
        "demand_gw": 30.0,
        "carbon_t": 4000.0,
    }) == []

    alerts = evaluate_thresholds({
        "timestamp": "2026-03-10T12:00:00+02:00",
        "demand_gw": 42.126,
        "carbon_t": 7500.5,
    })
    assert len(alerts) == 2
    by_type = {a["type"]: a for a in alerts}
    assert by_type["PEAK_GRID_DRAW"]["timestamp"] == "2026-03-10T10:00:00Z"
    assert by_type["PEAK_GRID_DRAW"]["triggered_value"] == 42.13
    assert by_type["HIGH_CARBON_EMISSIONS"]["timestamp"] == "2026-03-10T10:00:00Z"
    assert by_type["HIGH_CARBON_EMISSIONS"]["triggered_value"] == 7500.5


def test_alerting_handles_datetime_nan_and_none(monkeypatch, caplog):
    monkeypatch.setattr(settings, "peak_grid_draw", 40.0)
    monkeypatch.setattr(settings, "max_carbon_emissions", 6000.0)

    tz_plus_3 = timezone(timedelta(hours=3))
    alerts = evaluate_thresholds({
        "timestamp": datetime(2026, 3, 10, 15, 0, tzinfo=tz_plus_3),
        "demand_gw": float("nan"),
        "carbon_t": 7000.0,
    })
    assert len(alerts) == 1
    assert alerts[0]["type"] == "HIGH_CARBON_EMISSIONS"
    assert alerts[0]["timestamp"] == "2026-03-10T12:00:00Z"

    with caplog.at_level(logging.WARNING, logger="api.alerting"):
        assert evaluate_thresholds({"timestamp": None, "demand_gw": None}) == []
        bad_ts_alerts = evaluate_thresholds({"timestamp": "not-a-date", "demand_gw": 45.0})
    assert len(bad_ts_alerts) == 1
    assert len(caplog.records) >= 2

    monkeypatch.setattr(settings, "peak_grid_draw", 0.0)
    monkeypatch.setattr(settings, "max_carbon_emissions", 0.0)
    assert evaluate_thresholds({
        "timestamp": "2026-03-10T12:00:00Z",
        "demand_gw": None,
        "carbon_t": True,
    }) == []


def test_cache_thread_safety():
    _skip_without_live_data()
    clear_forecast_cache()
    ranges = ["24H", "7D", "MTD"]

    def worker(i: int):
        if i % 4 == 0:
            clear_forecast_cache()
        return _get_timeseries_data(ranges[i % len(ranges)])

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(12)))

    assert all("timeseries" in r and len(r["timeseries"]) > 0 for r in results)


def test_lifespan_starts_and_cancels_refresh_task(monkeypatch):
    monkeypatch.setattr(settings, "disable_background_refresh", False)
    monkeypatch.setattr(api_main, "model_needs_training", lambda: False)
    started = []
    taiwan_started = []

    async def fake_run_subprocess(script, _backend_dir, timeout=600.0):
        started.append(script)
        return True

    async def fake_taiwan_refresh():
        taiwan_started.append("taiwan")
        return True

    monkeypatch.setattr(api_main, "run_subprocess", fake_run_subprocess)
    monkeypatch.setattr(api_main, "perform_taiwan_refresh", fake_taiwan_refresh)
    with TestClient(app) as lifespan_client:
        resp = lifespan_client.get("/health")
        assert resp.status_code == 200
    assert started == ["data/data_ingest.py"]
    assert taiwan_started == ["taiwan"]


def test_cache_respects_ttl_setting(monkeypatch):
    _skip_without_live_data()
    clear_forecast_cache()
    monkeypatch.setattr(settings, "cache_ttl_seconds", 0)
    first = _get_timeseries_data("24H")
    second = _get_timeseries_data("24H")
    # With TTL=0, second call recomputes rather than returning the exact same cached dict object
    assert first is not second
    assert first["metadata"] == second["metadata"]


def test_ml_forecast_nan_actuals_json_safe():
    model = get_forecaster() or EnergyForecaster("no such file")

    base = pd.Timestamp("2026-03-10T00:00:00Z")
    rows = [
        {
            "timestamp": base + pd.Timedelta(hours=h),
            "demand_gw": 30.0 + (h % 6) * 0.5,
            "carbon_t": 2500.0 + (h % 6) * 50.0,
        }
        for h in range(49)
    ]
    rows[-3]["demand_gw"] = np.nan
    rows[-1]["carbon_t"] = np.nan
    df = pd.DataFrame(rows)

    result = model.generate_forecast(df)
    # Must serialize cleanly without NaN values
    serialized = json.dumps(result, allow_nan=False)
    assert serialized
    assert result["metadata"]["range_start"] < result["metadata"]["range_end"]


def test_data_ingest_path_and_zero_nd():
    expected_dir = Path(__file__).resolve().parent.parent / "backend" / "data"
    assert Path(data_ingest.PARQUET_PATH) == expected_dir / "demand.parquet"

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "result": {
            "records": [
                {"SETTLEMENT_DATE": "2026-03-10", "SETTLEMENT_PERIOD": 1, "ND": 0},
                {"SETTLEMENT_DATE": "2026-03-10", "SETTLEMENT_PERIOD": 2, "ND": None},
            ]
        }
    }
    with patch.object(data_ingest.requests, "get", return_value=mock_resp) as mock_get:
        df = data_ingest.fetch_neso_demand(limit=2)

    assert mock_get.call_args.kwargs.get("timeout") == data_ingest.REQUEST_TIMEOUT
    assert df["national_demand_mw"].iloc[0] == 0.0
    assert pd.isna(df["national_demand_mw"].iloc[1])


def test_run_subprocess_timeout_terminates_process(tmp_path):
    slow_script = tmp_path / "slow.py"
    slow_script.write_text("import time\ntime.sleep(10)\n")

    async def run():
        return await api_main.run_subprocess(str(slow_script), str(tmp_path), timeout=0.1)

    assert asyncio.run(run()) is False


def test_refresh_clears_cache_after_retrain(monkeypatch):
    clear_forecast_cache()
    monkeypatch.setattr(api_main, "model_needs_training", lambda: True)
    monkeypatch.setattr(api_main, "forecaster", object())

    sleep_calls = 0

    async def fake_sleep(_seconds):
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls > 1:
            raise asyncio.CancelledError()

    async def fake_run_subprocess(script, _backend_dir, timeout=600.0):
        if script == "ml/train_model.py":
            with api_main._cache_lock:
                api_main._forecast_cache["data"]["24H"] = {"stale": True}
                api_main._forecast_cache["timestamps"]["24H"] = 1e12
        return True

    monkeypatch.setattr(api_main.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(api_main, "run_subprocess", fake_run_subprocess)

    async def run():
        with pytest.raises(asyncio.CancelledError):
            await api_main.refresh_data_periodically()

    asyncio.run(run())

    assert api_main.forecaster is None
    with api_main._cache_lock:
        assert api_main._forecast_cache["data"] == {}
        assert api_main._forecast_cache["timestamps"] == {}


def test_data_ingest_uk_bst_and_dst_transitions():
    """NESO settlement periods are UK local time (Europe/London) and must convert to exact UTC."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "success": True,
        "result": {
            "records": [
                # Summer (BST = UTC+1): SP 1 on 2026-06-15 is 2026-06-14T23:00:00Z
                {"SETTLEMENT_DATE": "2026-06-15", "SETTLEMENT_PERIOD": 1, "ND": 25000},
                # Spring forward (2026-03-29, 46 periods): SP 46 is 22:30Z (23:30 BST)
                {"SETTLEMENT_DATE": "2026-03-29", "SETTLEMENT_PERIOD": 46, "ND": 22000},
                # Autumn fall-back (2026-10-25, 50 periods): SP 49 & SP 50 must map to 23:00Z & 23:30Z,
                # NOT overflow into 2026-10-26T00:00:00Z
                {"SETTLEMENT_DATE": "2026-10-25", "SETTLEMENT_PERIOD": 49, "ND": 21000},
                {"SETTLEMENT_DATE": "2026-10-25", "SETTLEMENT_PERIOD": 50, "ND": 20500},
                {"SETTLEMENT_DATE": "2026-10-26", "SETTLEMENT_PERIOD": 1, "ND": 20000},
            ]
        },
    }
    with patch.object(data_ingest.requests, "get", return_value=mock_resp):
        df = data_ingest.fetch_neso_demand(limit=5)

    expected = [
        pd.Timestamp("2026-03-29T22:30:00Z"),
        pd.Timestamp("2026-06-14T23:00:00Z"),
        pd.Timestamp("2026-10-25T23:00:00Z"),
        pd.Timestamp("2026-10-25T23:30:00Z"),
        pd.Timestamp("2026-10-26T00:00:00Z"),
    ]
    assert list(df.index) == expected


def test_data_ingest_carbon_end_boundary_and_fetch_limit():
    """fetch_carbon_intensity extends end by 30 min so single-point/final periods are included,
    and calculate_fetch_limit covers the previous month on the 1st of a month."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "data": [
            {"from": "2026-06-15T12:00Z", "intensity": {"actual": 120, "forecast": 125}}
        ]
    }
    ts = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)
    with patch.object(data_ingest.requests, "get", return_value=mock_resp) as mock_get:
        df = data_ingest.fetch_carbon_intensity(ts, ts)

    assert mock_get.call_count == 1
    assert "2026-06-15T12:00Z/2026-06-15T12:30Z" in mock_get.call_args.args[0]
    assert len(df) == 1

    # On April 1st, NESO lag can place latest actual in March (31 days), so limit must cover >= 33 days
    april_first = datetime(2026, 4, 1, 6, 0, tzinfo=timezone.utc)
    assert data_ingest.calculate_fetch_limit(april_first) >= 33 * 48


def test_data_ingest_refuses_partial_overwrite(tmp_path, monkeypatch):
    """A partial upstream outage (< 48 hourly rows) must not overwrite a healthy parquet file."""
    parquet_path = tmp_path / "demand.parquet"
    idx = pd.date_range("2026-03-01T00:00:00Z", periods=72, freq="1h")
    healthy = pd.DataFrame({"demand_gw": 30.0, "carbon_t": 2500.0}, index=idx)
    healthy.index.name = "timestamp"
    healthy.to_parquet(parquet_path)

    tiny_idx = pd.date_range("2026-03-10T00:00:00Z", periods=4, freq="30min")
    tiny_neso = pd.DataFrame({"national_demand_mw": 25000.0}, index=tiny_idx)
    tiny_carbon = pd.DataFrame({"intensity_actual": 100.0, "intensity_forecast": 100.0}, index=tiny_idx)

    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500: tiny_neso)
    monkeypatch.setattr(data_ingest, "fetch_elexon_demand", lambda *_a, **_k: pd.DataFrame())
    monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e: tiny_carbon)

    with pytest.raises(SystemExit) as exc:
        data_ingest.main()
    assert exc.value.code == 1
    # Existing healthy dataset must remain intact
    assert len(pd.read_parquet(parquet_path)) == 72


def test_7d_timeseries_does_not_sweep_missing_past_hours_into_future(tmp_path, monkeypatch):
    """In 7D/MTD mode, missing/NaN historical energy actuals must not be appended as future predictions."""
    model = api_main.get_forecaster() or EnergyForecaster("no such file")

    base = pd.Timestamp("2026-03-01T00:00:00Z")
    idx = pd.date_range(base, periods=72, freq="1h")
    df = pd.DataFrame(
        {"demand_gw": 30.0, "carbon_t": 2500.0},
        index=idx,
    )
    df.index.name = "timestamp"
    # Introduce a NaN energy value inside the last 24h AND on the final actual hour
    df.iloc[-5, 0] = np.nan
    df.iloc[-1, 0] = np.nan
    parquet_path = tmp_path / "demand.parquet"
    df.to_parquet(parquet_path)

    clear_forecast_cache()
    monkeypatch.setattr(api_main, "HISTORICAL_FILE", parquet_path)

    result = _get_timeseries_data("7D")
    timestamps = [pt["timestamp"] for pt in result["timeseries"]]
    assert timestamps == sorted(timestamps), "Timeseries timestamps must be strictly chronological"
    assert len(timestamps) == len(set(timestamps)), "Timeseries must not contain duplicate timestamps"

    latest_actual = result["metadata"]["latest_actual"]
    future_points = [pt for pt in result["timeseries"] if pt["timestamp"] > latest_actual]
    assert len(future_points) == 24
    assert all(pt["energy_draw"]["predicted"] is not None for pt in future_points)

    # Active alerts must not duplicate h=0 between ml_forecast and evaluate_thresholds
    h0_alerts = [a for a in result["active_alerts"] if a["timestamp"] == latest_actual]
    assert len(h0_alerts) == len({(a["timestamp"], a["type"]) for a in h0_alerts})


def test_missing_historical_data_returns_503(tmp_path, monkeypatch):
    clear_forecast_cache()
    monkeypatch.setattr(api_main, "HISTORICAL_FILE", tmp_path / "does_not_exist.parquet")
    resp = client.get("/api/v1/metrics/timeseries?range=24H")
    assert resp.status_code == 503
    body = resp.json()
    assert "error" in body and "detail" in body


def test_timeseries_reports_refresh_in_progress(monkeypatch):
    _skip_without_live_data()
    clear_forecast_cache()
    monkeypatch.setattr(api_main, "_refresh_in_progress", True)
    resp = client.get("/api/v1/metrics/timeseries?range=24H")
    assert resp.status_code == 200
    assert resp.json()["metadata"]["data_refresh_in_progress"] is True

    monkeypatch.setattr(api_main, "_refresh_in_progress", False)
    resp = client.get("/api/v1/metrics/timeseries?range=24H")
    assert resp.status_code == 200
    # Flag is applied at response time, so a cached payload cannot stick on True.
    assert resp.json()["metadata"]["data_refresh_in_progress"] is False



def test_every_start_refreshes_at_once(monkeypatch):
    refresh_calls = []
    sleep_delays = []

    async def fake_refresh():
        refresh_calls.append("refresh")
        return True

    async def fake_sleep(seconds):
        sleep_delays.append(seconds)
        raise asyncio.CancelledError()

    monkeypatch.setattr(api_main, "perform_data_refresh", fake_refresh)
    monkeypatch.setattr(api_main.asyncio, "sleep", fake_sleep)

    async def run():
        with pytest.raises(asyncio.CancelledError):
            await api_main.refresh_data_periodically()

    asyncio.run(run())
    assert refresh_calls == ["refresh"]
    assert sleep_delays == [api_main._refresh_interval_seconds()]



def test_failed_refresh_retries_sooner_than_one_hour(monkeypatch):
    monkeypatch.setattr(settings, "refresh_retry_seconds", 300)
    sleep_delays = []

    async def fake_refresh():
        return False

    async def fake_sleep(seconds):
        sleep_delays.append(seconds)
        raise asyncio.CancelledError()

    monkeypatch.setattr(api_main, "perform_data_refresh", fake_refresh)
    monkeypatch.setattr(api_main.asyncio, "sleep", fake_sleep)

    async def run():
        with pytest.raises(asyncio.CancelledError):
            await api_main.refresh_data_periodically()

    asyncio.run(run())
    assert sleep_delays == [300]
    assert sleep_delays[0] < 900
    assert api_main._refresh_retry_seconds() >= 30



def test_overlapping_refreshes_cannot_run_together(monkeypatch):
    running = 0
    max_running = 0

    async def fake_run_subprocess(script, _backend_dir, timeout=600.0):
        nonlocal running, max_running
        running += 1
        max_running = max(max_running, running)
        await asyncio.sleep(0.05)
        running -= 1
        return False

    monkeypatch.setattr(api_main, "run_subprocess", fake_run_subprocess)

    async def run():
        return await asyncio.gather(
            api_main.perform_data_refresh(),
            api_main.perform_data_refresh(),
        )

    results = asyncio.run(run())
    assert max_running == 1
    assert results.count(False) == 2
    assert api_main._refresh_in_progress is False


def test_data_ingest_dst_days_have_contiguous_settlement_periods():
    """Spring day has 46 periods and autumn day has 50, each 30 minutes apart in UTC."""
    for settlement_date, period_count in (("2026-03-29", 46), ("2026-10-25", 50)):
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "success": True,
            "result": {
                "records": [
                    {
                        "SETTLEMENT_DATE": settlement_date,
                        "SETTLEMENT_PERIOD": period,
                        "ND": 20000 + period,
                    }
                    for period in range(1, period_count + 1)
                ]
            },
        }
        with patch.object(data_ingest.requests, "get", return_value=mock_resp):
            df = data_ingest.fetch_neso_demand(limit=period_count)

        assert len(df) == period_count
        deltas = df.index.to_series().diff().dropna()
        assert (deltas == pd.Timedelta(minutes=30)).all()
        assert df.index.is_unique


def test_ingest_joins_dst_demand_with_carbon_on_utc(tmp_path, monkeypatch):
    """Demand converted to UTC must line up with carbon intensity on both clock-change days."""
    parquet_path = tmp_path / "demand.parquet"
    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    monkeypatch.setattr(data_ingest, "calculate_fetch_limit", lambda now=None: 60)

    def _neso_index(settlement_date, periods):
        stamps = []
        for period in range(1, periods + 1):
            day = datetime.strptime(settlement_date, "%Y-%m-%d")
            midnight_uk = datetime(day.year, day.month, day.day, tzinfo=data_ingest.UK_TZ)
            stamps.append(midnight_uk.astimezone(timezone.utc) + timedelta(minutes=30 * (period - 1)))
        return pd.DatetimeIndex(stamps)

    for settlement_date, periods, expected_hours in (
        ("2026-03-29", 46, 23),
        ("2026-10-25", 50, 25),
    ):
        idx = _neso_index(settlement_date, periods)
        neso = pd.DataFrame({"national_demand_mw": 30000.0}, index=idx)
        carbon = pd.DataFrame(
            {"intensity_actual": 100.0, "intensity_forecast": 110.0},
            index=idx,
        )
        monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500, frame=neso: frame)
        monkeypatch.setattr(data_ingest, "fetch_elexon_demand", lambda *_a, **_k: pd.DataFrame())
        monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e, frame=carbon: frame)
        if parquet_path.exists():
            parquet_path.unlink()
        data_ingest.main()
        saved = pd.read_parquet(parquet_path)
        assert len(saved) == expected_hours
        assert saved["demand_gw"].notna().all()
        assert saved["carbon_t"].notna().all()


def test_ingest_keeps_demand_during_a_carbon_outage(tmp_path, monkeypatch):
    """Hours without carbon intensity keep their energy value; carbon stays empty, never zero."""
    parquet_path = tmp_path / "demand.parquet"
    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    idx = pd.date_range("2026-12-19T00:00:00Z", periods=96, freq="30min")
    neso = pd.DataFrame({"national_demand_mw": 30000.0}, index=idx)
    carbon = pd.DataFrame({"intensity_actual": 100.0, "intensity_forecast": 110.0}, index=idx[:40])
    monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500: neso)
    monkeypatch.setattr(data_ingest, "fetch_elexon_demand", lambda *_a, **_k: pd.DataFrame())
    monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e: carbon)
    data_ingest.main()
    saved = pd.read_parquet(parquet_path)
    assert len(saved) == 48
    assert saved["demand_gw"].notna().all()
    assert saved["carbon_t"].notna().sum() == 20


def test_data_ingest_refuses_to_overwrite_larger_dataset(tmp_path, monkeypatch):
    """A shorter incomplete fetch must not replace a larger healthy parquet file."""
    parquet_path = tmp_path / "demand.parquet"
    idx = pd.date_range("2026-03-01T00:00:00Z", periods=200, freq="1h")
    healthy = pd.DataFrame({"demand_gw": 30.0, "carbon_t": 2500.0}, index=idx)
    healthy.index.name = "timestamp"
    healthy.to_parquet(parquet_path)

    short_idx = pd.date_range("2026-03-08T00:00:00Z", periods=160, freq="30min")  # 80 hourly rows
    short_neso = pd.DataFrame({"national_demand_mw": 25000.0}, index=short_idx)
    short_carbon = pd.DataFrame(
        {"intensity_actual": 100.0, "intensity_forecast": 100.0},
        index=short_idx,
    )

    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    monkeypatch.setattr(data_ingest, "calculate_fetch_limit", lambda now=None: 434)
    monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500: short_neso)
    monkeypatch.setattr(data_ingest, "fetch_elexon_demand", lambda *_a, **_k: pd.DataFrame())
    monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e: short_carbon)

    with pytest.raises(SystemExit) as exc:
        data_ingest.main()
    assert exc.value.code == 1
    saved = pd.read_parquet(parquet_path)
    assert len(saved) == 200
    assert saved.index.max() == idx.max()


def test_data_ingest_allows_complete_shorter_window(tmp_path, monkeypatch):
    """A complete fetch of the current shorter window may replace an older longer file."""
    parquet_path = tmp_path / "demand.parquet"
    idx = pd.date_range("2026-02-01T00:00:00Z", periods=400, freq="1h")
    healthy = pd.DataFrame({"demand_gw": 30.0, "carbon_t": 2500.0}, index=idx)
    healthy.index.name = "timestamp"
    healthy.to_parquet(parquet_path)

    # 180 hourly rows from 360 half-hours, ending after the existing latest timestamp.
    new_idx = pd.date_range("2026-03-10T00:00:00Z", periods=360, freq="30min")
    new_neso = pd.DataFrame({"national_demand_mw": 25000.0}, index=new_idx)
    new_carbon = pd.DataFrame(
        {"intensity_actual": 100.0, "intensity_forecast": 100.0},
        index=new_idx,
    )

    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    monkeypatch.setattr(data_ingest, "calculate_fetch_limit", lambda now=None: 434)
    monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500: new_neso)
    monkeypatch.setattr(data_ingest, "fetch_elexon_demand", lambda *_a, **_k: pd.DataFrame())
    monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e: new_carbon)

    data_ingest.main()
    saved = pd.read_parquet(parquet_path)
    assert len(saved) == 180
    assert saved.index.max() > idx.max()


def test_api_works_without_slowapi_and_serves_the_built_page():
    """On one computer slowapi may be missing; the API and the built page must still work."""
    code = (
        "import sys; sys.modules['slowapi'] = None\n"
        "import api.main as m\n"
        "from fastapi.testclient import TestClient\n"
        "c = TestClient(m.app)\n"
        "assert m.Limiter is None\n"
        "assert c.get('/health').status_code == 200\n"
        "page = c.get('/')\n"
        "built = (m.FRONTEND_DIST / 'index.html').is_file()\n"
        "assert page.status_code == (200 if built else 404)\n"
        "assert not built or 'EcoShift' in page.text\n"
    )
    backend = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend"))
    env = {**os.environ, "DISABLE_BACKGROUND_REFRESH": "true"}
    done = subprocess.run([sys.executable, "-c", code], cwd=backend, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def _half_hours(start, periods, mw):
    idx = pd.date_range(start, periods=periods, freq="30min", tz="UTC")
    frame = pd.DataFrame({"national_demand_mw": mw}, index=idx)
    frame.index.name = "timestamp"
    return frame


def _carbon_for(index, intensity=100.0):
    return pd.DataFrame(
        {"intensity_actual": intensity, "intensity_forecast": intensity},
        index=index,
    )


def test_elexon_fills_after_the_last_neso_half_hour(tmp_path, monkeypatch):
    parquet_path = tmp_path / "demand.parquet"
    neso = _half_hours("2026-12-22T00:00:00Z", 4, 30000.0)
    elexon = _half_hours("2026-12-22T01:00:00Z", 6, 28000.0)
    combined_index = neso.index.union(elexon.index[elexon.index > neso.index.max()])
    carbon = _carbon_for(combined_index)

    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500: neso)
    monkeypatch.setattr(data_ingest, "fetch_elexon_demand", lambda *_a, **_k: elexon)
    monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e: carbon)

    data_ingest.main()
    saved = pd.read_parquet(parquet_path)
    assert saved.index.max() == pd.Timestamp("2026-12-22T03:00:00Z")
    assert len(saved) == 4
    assert saved.loc[pd.Timestamp("2026-12-22T02:00:00Z"), "demand_gw"] == pytest.approx(28.0)


def test_neso_wins_on_overlap_with_elexon(tmp_path, monkeypatch):
    parquet_path = tmp_path / "demand.parquet"
    neso = _half_hours("2026-12-22T00:00:00Z", 4, 30000.0)
    elexon = _half_hours("2026-12-22T00:00:00Z", 6, 20000.0)
    carbon = _carbon_for(elexon.index)

    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500: neso)
    monkeypatch.setattr(data_ingest, "fetch_elexon_demand", lambda *_a, **_k: elexon)
    monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e: carbon)

    data_ingest.main()
    saved = pd.read_parquet(parquet_path)
    assert saved.loc[pd.Timestamp("2026-12-22T00:00:00Z"), "demand_gw"] == pytest.approx(30.0)
    assert saved.loc[pd.Timestamp("2026-12-22T01:00:00Z"), "demand_gw"] == pytest.approx(30.0)
    assert saved.loc[pd.Timestamp("2026-12-22T02:00:00Z"), "demand_gw"] == pytest.approx(20.0)


def test_elexon_failure_keeps_neso(tmp_path, monkeypatch):
    parquet_path = tmp_path / "demand.parquet"
    neso = _half_hours("2026-12-22T00:00:00Z", 4, 30000.0)
    carbon = _carbon_for(neso.index)

    def boom(*_a, **_k):
        raise RuntimeError("Elexon unavailable")

    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500: neso)
    monkeypatch.setattr(data_ingest, "fetch_elexon_demand", boom)
    monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e: carbon)

    data_ingest.main()
    saved = pd.read_parquet(parquet_path)
    assert len(saved) == 2
    assert saved["demand_gw"].iloc[0] == pytest.approx(30.0)


def test_incomplete_last_hour_is_left_out(tmp_path, monkeypatch):
    parquet_path = tmp_path / "demand.parquet"
    neso = _half_hours("2026-12-22T00:00:00Z", 5, 30000.0)
    carbon = _carbon_for(neso.index)

    monkeypatch.setattr(data_ingest, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(data_ingest, "PARQUET_PATH", str(parquet_path))
    monkeypatch.setattr(data_ingest, "fetch_neso_demand", lambda limit=500: neso)
    monkeypatch.setattr(data_ingest, "fetch_elexon_demand", lambda *_a, **_k: pd.DataFrame())
    monkeypatch.setattr(data_ingest, "fetch_carbon_intensity", lambda s, e: carbon)

    data_ingest.main()
    saved = pd.read_parquet(parquet_path)
    assert list(saved.index) == [
        pd.Timestamp("2026-12-22T00:00:00Z"),
        pd.Timestamp("2026-12-22T01:00:00Z"),
    ]


def test_elexon_parser_reads_start_time_and_outturn():
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "data": [
            {
                "publishTime": "2026-12-23T00:30:00Z",
                "startTime": "2026-12-23T00:00:00Z",
                "settlementDate": "2026-12-23",
                "settlementPeriod": 1,
                "initialDemandOutturn": 26090,
                "initialTransmissionSystemDemandOutturn": 27474,
            }
        ]
    }
    with patch.object(data_ingest.requests, "get", return_value=mock_resp) as mock_get:
        df = data_ingest.fetch_elexon_demand("2026-12-22", "2026-12-23")

    assert mock_get.call_args.kwargs["params"]["format"] == "json"
    assert df["national_demand_mw"].iloc[0] == 26090.0
    assert df.index[0] == pd.Timestamp("2026-12-23T00:00:00Z")


