import asyncio
import os
import sys
import time

import httpx
import pytest

# Add backend directory to path so we can import the FastAPI app directly
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend")))
from api.main import app, clear_forecast_cache


async def fetch(url: str, client: httpx.AsyncClient):
    start = time.perf_counter()
    response = await client.get(url)
    elapsed = time.perf_counter() - start
    return response.status_code, elapsed


@pytest.mark.asyncio
async def test_non_blocking():
    clear_forecast_cache()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Start a cold request to /api/v1/metrics/timeseries (triggers parquet load + ML inference)
        task_inference = asyncio.create_task(
            fetch("/api/v1/metrics/timeseries", client)
        )

        # Give it a moment to enter the threadpool worker
        await asyncio.sleep(0.01)

        # Fire 5 concurrent requests to lightweight /health
        lightweight_tasks = [
            fetch("/health", client) for _ in range(5)
        ]

        light_results = await asyncio.gather(*lightweight_tasks)
        inf_status, inf_time = await task_inference

    assert inf_status == 200, f"Expected 200 from timeseries, got {inf_status}"
    for i, (status, elapsed) in enumerate(light_results):
        assert status == 200, f"Health check {i + 1} failed with status {status}"
        assert elapsed < 0.5, (
            f"Lightweight /health request {i + 1} took {elapsed:.4f}s "
            f"(timeseries took {inf_time:.4f}s) — event loop may be blocked"
        )


if __name__ == "__main__":
    asyncio.run(test_non_blocking())
