import asyncio
import json
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi.testclient import TestClient

os.environ["DISABLE_BACKGROUND_REFRESH"] = "true"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend")))
from api import main as api_main
from data import taiwan

TW_TZ = ZoneInfo("Asia/Taipei")
UTF8_BOM = b"\xef\xbb\xbf"


def _sample_gen_bytes(dt_str="2026-12-24T01:00:00", gas_mw="500.0"):
    payload = {
        "DateTime": dt_str,
        "aaData": [
            {"機組類型": "燃氣", "機組名稱": "大潭CC#1", "淨發電量(MW)": gas_mw},
            {"機組類型": "民營電廠-燃氣", "機組名稱": "海湖#1", "淨發電量(MW)": "250.0"},
            {"機組類型": "燃氣", "機組名稱": "小計", "淨發電量(MW)": "9999.0(50.0%)"},
            {"機組類型": "燃煤", "機組名稱": "林口#1", "淨發電量(MW)": "600.0"},
            {"機組類型": "民營電廠-燃煤", "機組名稱": "和平#1", "淨發電量(MW)": "400.0"},
            {"機組類型": "風力", "機組名稱": "離岸風電", "淨發電量(MW)": "300.0"},
            {"機組類型": "風力", "機組名稱": "小計(註5)", "淨發電量(MW)": "300.0(10%)"},
            {"機組類型": "太陽能", "機組名稱": "太陽光電", "淨發電量(MW)": "150.0"},
            {"機組類型": "水力", "機組名稱": "德基", "淨發電量(MW)": "100.0"},
            {"機組類型": "水力", "機組名稱": "其它購電小水力", "淨發電量(MW)": "N/A"},
            {"機組類型": "核能", "機組名稱": "核三#2", "淨發電量(MW)": "0.0"},
            {"機組類型": "汽電共生", "機組名稱": "汽電共生", "淨發電量(MW)": "200.0"},
            {"機組類型": "儲能", "機組名稱": "明潭#5", "淨發電量(MW)": "120.0"},
            {"機組類型": "儲能", "機組名稱": "電池充電", "淨發電量(MW)": "-40.0"},
            {
                "機組類型": "儲能負載(Energy Storage System Load)</b>",
                "機組名稱": "電池(註16)",
                "淨發電量(MW)": "-17.4",
            },
            {
                "機組類型": "儲能負載(Energy Storage System Load)</b>",
                "機組名稱": "明潭抽蓄",
                "淨發電量(MW)": "80.0",
            },
            {"機組類型": "燃料油", "機組名稱": "協和#4", "淨發電量(MW)": "50.0"},
            {"機組類型": "柴油", "機組名稱": "離島柴油", "淨發電量(MW)": "20.0"},
            {"機組類型": "其它再生能源", "機組名稱": "地熱", "淨發電量(MW)": "10.0"},
            {"機組類型": "海洋能", "機組名稱": "新機組", "淨發電量(MW)": "5.0"},
            {"機組類型": "燃料油", "機組名稱": "離島其它(註4)", "淨發電量(MW)": "-"},
        ],
    }
    return UTF8_BOM + json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _sample_summary_bytes(curr_load="2563.0", peak="3250.0", yday_peak="3198.5"):
    payload = {
        "success": "true",
        "records": [
            {"curr_load": curr_load, "curr_util_rate": "70"},
            {
                "fore_maxi_sply_capacity": "4234.0",
                "fore_peak_dema_load": peak,
                "fore_peak_resv_capacity": "984.0",
                "fore_peak_resv_rate": "30.28",
                "fore_peak_resv_indicator": "G",
                "fore_peak_hour_range": "13:00-16:00",
                "publish_time": "115.12.24(四)01:00",
            },
            {
                "yday_date": "115.12.23",
                "yday_peak_dema_load": yday_peak,
                "yday_peak_resv_rate": "30.37",
            },
        ],
    }
    return UTF8_BOM + json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _sample_daily_csv_bytes():
    lines = [
        "日期,淨尖峰供電能力(萬瓩),尖峰負載(萬瓩),備轉容量(萬瓩),備轉容量率(%)",
        "20251101,3500.0,3000.0,500.0,16.67",
        "20251102,3520.0,3100.0,420.0,13.55",
        "20261101,3800.0,3200.0,600.0,18.75",
        "20261102,3850.0,3300.0,550.0,16.67",
    ]
    return UTF8_BOM + ("\n".join(lines) + "\n").encode("utf-8")


def test_grouping_skips_subtotals_na_and_charging_storage():
    parsed = taiwan.parse_generation_payload(
        json.loads(taiwan.decode_utf8_bom(_sample_gen_bytes()))
    )
    groups = parsed["groups_gw"]

    assert groups["gas"] == pytest.approx(0.75)     # 500 + 250 MW, subtotal skipped
    assert groups["coal"] == pytest.approx(1.0)     # 600 + 400 MW
    assert groups["wind"] == pytest.approx(0.3)     # subtotal(註5) skipped
    assert groups["solar"] == pytest.approx(0.15)
    assert groups["hydro"] == pytest.approx(0.1)    # N/A skipped
    assert groups["nuclear"] == pytest.approx(0.0)
    assert groups["cogen"] == pytest.approx(0.2)
    assert groups["storage"] == pytest.approx(0.12) # negative storage skipped; 儲能負載 excluded
    assert groups["other"] == pytest.approx(0.085)  # 50 + 20 + 10 + 5 MW; '-' skipped
    assert parsed["total_gw"] == pytest.approx(2.705)

    ordered, total = taiwan.format_groups_list(groups)
    assert total == pytest.approx(2.705)
    assert ordered[0]["key"] == "coal"
    assert ordered[1]["key"] == "gas"
    assert abs(sum(item["share"] for item in ordered) - 100.0) <= 0.5


def test_wan_kw_to_gw_conversion():
    assert taiwan.wan_kw_to_gw("2563.0") == pytest.approx(25.63)
    assert taiwan.wan_kw_to_gw("3250.0") == pytest.approx(32.5)
    assert taiwan.wan_kw_to_gw("3198.5") == pytest.approx(31.985)
    assert taiwan.wan_kw_to_gw("N/A") is None
    assert taiwan.wan_kw_to_gw("") is None


def test_roc_year_parsing():
    assert taiwan.parse_roc_date("115.12.23").isoformat() == "2026-12-23"
    assert taiwan.parse_roc_date("114/01/05").isoformat() == "2025-01-05"
    assert taiwan.parse_roc_date("20251101").isoformat() == "2025-11-01"

    dt = taiwan.parse_roc_datetime("115.12.24(四)01:00")
    assert dt == datetime(2026, 12, 24, 1, 0, tzinfo=TW_TZ)

    summary = taiwan.parse_summary_payload(
        json.loads(taiwan.decode_utf8_bom(_sample_summary_bytes()))
    )
    assert summary["curr_load_gw"] == pytest.approx(25.63)
    assert summary["forecast"]["peak_gw"] == pytest.approx(32.5)
    assert summary["forecast"]["reserve_rate"] == pytest.approx(30.28)
    assert summary["forecast"]["hour_range"] == "13:00-16:00"
    assert summary["yesterday"]["date"] == "2026-12-23"
    assert summary["yesterday"]["peak_gw"] == pytest.approx(31.985)


def test_one_source_failing_keeps_last_good_values(tmp_path):
    store = taiwan.TaiwanStore(parquet_path=tmp_path / "taiwan.parquet")
    now = datetime(2026, 12, 24, 1, 15, tzinfo=TW_TZ)
    calls = []

    def ok_fetcher(url):
        calls.append(url)
        if url == taiwan.GEN_URL:
            return _sample_gen_bytes()
        if url == taiwan.SUMMARY_URL:
            return _sample_summary_bytes()
        if url == taiwan.DAILY_URL:
            return _sample_daily_csv_bytes()
        raise AssertionError(f"Unexpected URL: {url}")

    assert store.refresh(fetcher=ok_fetcher, now=now) is True
    assert calls.count(taiwan.DAILY_URL) == 1

    # Second refresh on the same day: summary fails, daily CSV must not be re-fetched.
    def summary_fails(url):
        calls.append(url)
        if url == taiwan.GEN_URL:
            return _sample_gen_bytes(dt_str="2026-12-24T01:15:00", gas_mw="600.0")
        if url == taiwan.SUMMARY_URL:
            raise ConnectionError("timeout")
        raise AssertionError("Daily CSV should be fetched at most once per day")

    assert store.refresh(fetcher=summary_fails, now=now + timedelta(minutes=15)) is False
    assert calls.count(taiwan.DAILY_URL) == 1

    payload = store.get_payload(now=now + timedelta(minutes=20))
    assert payload["problems"] == [taiwan.PROBLEM_SUMMARY]
    # Last good forecast and yesterday values remain available.
    assert payload["forecast"]["peak_gw"] == pytest.approx(32.5)
    assert payload["yesterday"]["peak_gw"] == pytest.approx(31.985)
    # Generation updated to the new reading.
    assert payload["latest"]["time"] == "2026-12-24T01:15:00+08:00"
    # The demand is unknown then: the generation is no stand-in for it.
    assert payload["latest"]["load_gw"] is None or payload["latest"]["load_gw"] == payload["readings_24h"][0]["load_gw"]
    assert len(payload["readings_24h"]) == 1
    # The day after, "today's" peak of the day before is not shown any more.
    later = store.get_payload(now=now + timedelta(days=1, hours=1))
    assert later["forecast"] is None and later["yesterday"] is None
    assert later["readings_24h"] == []


def test_a_month_that_is_not_over_is_compared_with_the_same_days():
    rows = [{"date": f"{y}-12-{d:02d}", "peak_gw": 30.0 if d <= 10 else 40.0, "reserve_rate": None}
            for y, last in ((2025, 31), (2026, 10)) for d in range(1, last + 1)]
    out = taiwan.compute_month_comparison(rows)
    assert (out["latest_days"], out["prev_year_days"]) == (10, 10)
    assert out["latest_avg_peak_gw"] == out["prev_year_avg_peak_gw"] == 30.0


def test_same_reading_twice_stored_once(tmp_path):
    parquet_path = tmp_path / "taiwan.parquet"
    store = taiwan.TaiwanStore(parquet_path=parquet_path)
    now = datetime(2026, 12, 24, 1, 10, tzinfo=TW_TZ)

    def fetcher(url):
        if url == taiwan.GEN_URL:
            return _sample_gen_bytes(dt_str="2026-12-24T01:00:00")
        if url == taiwan.SUMMARY_URL:
            return _sample_summary_bytes()
        return _sample_daily_csv_bytes()

    store.refresh(fetcher=fetcher, now=now)
    store.refresh(fetcher=fetcher, now=now + timedelta(minutes=5))

    df = pd.read_parquet(parquet_path)
    assert len(df) == 1

    def next_fetcher(url):
        if url == taiwan.GEN_URL:
            return _sample_gen_bytes(dt_str="2026-12-24T01:15:00")
        if url == taiwan.SUMMARY_URL:
            return _sample_summary_bytes(curr_load="2580.0")
        return _sample_daily_csv_bytes()

    store.refresh(fetcher=next_fetcher, now=now + timedelta(minutes=15))
    df2 = pd.read_parquet(parquet_path)
    assert len(df2) == 2


def test_taiwan_api_and_health_endpoints(tmp_path, monkeypatch):
    store = taiwan.TaiwanStore(parquet_path=tmp_path / "taiwan.parquet")
    now = datetime(2026, 12, 24, 1, 10, tzinfo=TW_TZ)

    # Build 400 days of CSV so we can verify daily_history caps at 365 while YoY uses full months.
    start = datetime(2025, 10, 20, tzinfo=TW_TZ).date()
    csv_lines = ["日期,淨尖峰供電能力(萬瓩),尖峰負載(萬瓩),備轉容量(萬瓩),備轉容量率(%)"]
    for i in range(400):
        d = start + timedelta(days=i)
        peak = 3000.0 if d.year == 2025 else 3150.0
        csv_lines.append(f"{d.strftime('%Y%m%d')},3800.0,{peak},600.0,18.0")
    long_csv = UTF8_BOM + ("\n".join(csv_lines) + "\n").encode("utf-8")

    def fetcher(url):
        if url == taiwan.GEN_URL:
            return _sample_gen_bytes(dt_str="2026-12-24T01:00:00")
        if url == taiwan.SUMMARY_URL:
            return _sample_summary_bytes()
        return long_csv

    store.refresh(fetcher=fetcher, now=now)
    monkeypatch.setattr(taiwan, "store", store)

    client = TestClient(api_main.app)
    resp = client.get("/api/v1/taiwan")
    assert resp.status_code == 200
    body = resp.json()

    assert body["timezone"] == "Asia/Taipei"
    assert body["latest"]["load_gw"] == pytest.approx(25.63)
    assert len(body["latest"]["groups"]) == len(taiwan.GROUPS)
    assert body["forecast"]["peak_gw"] == pytest.approx(32.5)
    assert body["yesterday"]["peak_gw"] == pytest.approx(31.985)
    assert len(body["readings_24h"]) == 1
    assert len(body["daily_history"]) == 365
    assert body["month_comparison"] is not None
    assert body["month_comparison"]["latest_month"] == "2026-11"
    assert body["month_comparison"]["prev_year_month"] == "2025-11"
    assert body["problems"] == []

    health = client.get("/health")
    assert health.status_code == 200
    hbody = health.json()
    assert hbody["status"] == "ok"
    assert "data_available" in hbody
    assert "model_loaded" in hbody
    assert hbody["taiwan"]["data_available"] is True
    assert hbody["taiwan"]["latest_time"] == "2026-12-24T01:00:00+08:00"
    assert isinstance(hbody["taiwan"]["age_seconds"], int)
    assert hbody["taiwan"]["problems"] == []


def test_taiwan_and_gb_refreshes_are_isolated(monkeypatch):
    async def failing_gb(*_args, **_kwargs):
        return False

    monkeypatch.setattr(api_main, "run_subprocess", failing_gb)
    monkeypatch.setattr(taiwan, "refresh", lambda: True)

    async def run():
        gb_ok = await api_main.perform_data_refresh()
        tw_ok = await api_main.perform_taiwan_refresh()
        return gb_ok, tw_ok

    gb_ok, tw_ok = asyncio.run(run())
    assert gb_ok is False
    assert tw_ok is True

    async def succeeding_gb(*_args, **_kwargs):
        return True

    def crashing_tw():
        raise RuntimeError("boom")

    monkeypatch.setattr(api_main, "run_subprocess", succeeding_gb)
    monkeypatch.setattr(api_main, "model_needs_training", lambda: False)
    monkeypatch.setattr(taiwan, "refresh", crashing_tw)

    gb_ok2, tw_ok2 = asyncio.run(run())
    assert gb_ok2 is True
    assert tw_ok2 is False


def test_daily_peaks_are_read_in_the_size_taipower_really_writes():
    """The file says wan kW and carries a tenth of it; the page showed 3.2 GW for Taiwan."""
    text = ("日期,淨尖峰供電能力(萬瓩),尖峰負載(萬瓩),備轉容量(萬瓩),備轉容量率(%)\n"
            "20261129,331.32,278.29,53.03,19.1\n20261130,387.61,317.06,70.55,22.3\n")
    assert [r["peak_gw"] for r in taiwan.parse_daily_csv(text)] == [27.829, 31.706]
    right = text.replace("278.29", "2782.9").replace("317.06", "3170.6")
    assert [r["peak_gw"] for r in taiwan.parse_daily_csv(right)] == [27.829, 31.706]
