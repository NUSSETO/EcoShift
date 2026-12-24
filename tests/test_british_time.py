"""Days of the British view follow the British clock, not UTC."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from api.main import _build_summary_csv  # noqa: E402


def test_the_first_hour_of_a_summer_day_belongs_to_that_day():
    rows = [{"timestamp": t, "energy_draw": {"actual": v}, "carbon_emissions": {"actual": None}}
            for t, v in (("2026-07-01T22:00:00Z", 20.0), ("2026-07-01T23:00:00Z", 25.0))]
    lines = _build_summary_csv(rows).strip().splitlines()
    assert [line.split(",")[0] for line in lines[1:]] == ["2026-07-01", "2026-07-02"]
