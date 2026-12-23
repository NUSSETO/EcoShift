import asyncio
import os
import sys
import time

import httpx
import pytest

os.environ["DISABLE_BACKGROUND_REFRESH"] = "true"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend")))
from api.main import app, clear_forecast_cache, HISTORICAL_FILE, MODEL_FILE


async def fetch(url: str, client: httpx.AsyncClient):
    start = time.perf_counter()
    response = await client.get(url)
    elapsed = time.perf_counter() - start
    return response.status_code, elapsed


def test_non_blocking(tmp_path, monkeypatch):
    import api.main as api_main
    from ml.ml_forecast import EnergyForecaster

    if not HISTORICAL_FILE.exists():
        import pandas as pd
        idx = pd.date_range("2026-12-01T00:00:00Z", periods=24 * 20, freq="1h")
        frame = pd.DataFrame({"demand_gw": 30.0, "carbon_t": 2400.0}, index=idx)
        frame.index.name = "timestamp"
        path = tmp_path / "demand.parquet"
        frame.to_parquet(path)
        monkeypatch.setattr(api_main, "HISTORICAL_FILE", path)
    if not MODEL_FILE.exists():
        fallback = EnergyForecaster("no such file")
        monkeypatch.setattr(api_main, "get_forecaster", lambda: fallback)

    async def run():
        clear_forecast_cache()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_inference = asyncio.create_task(
                fetch("/api/v1/metrics/timeseries", client)
            )
            await asyncio.sleep(0.01)
            lightweight_tasks = [fetch("/health", client) for _ in range(5)]
            light_results = await asyncio.gather(*lightweight_tasks)
            inf_status, inf_time = await task_inference

        assert inf_status == 200, f"Expected 200 from timeseries, got {inf_status}"
        for i, (status, elapsed) in enumerate(light_results):
            assert status == 200, f"Health check {i + 1} failed with status {status}"
            assert elapsed < 0.5, (
                f"Lightweight /health request {i + 1} took {elapsed:.4f}s "
                f"(timeseries took {inf_time:.4f}s) — event loop may be blocked"
            )

    asyncio.run(run())


if __name__ == "__main__":
    test_non_blocking()
