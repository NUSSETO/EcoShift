"""
Fetch Taipower open data and keep a growing parquet log of Taiwan readings.

Sources (all public, UTF-8 with optional BOM, 20s timeout):
- d006001/001.json: net generation by unit (MW)
- d006020/001.json: current load, today's peak forecast, yesterday's peak (wan kW)
- d006005/001.csv: daily peak and reserve rate since Jan 1 of last year (fetched <= 1/day)
"""

import calendar
import csv
import io
import json
import logging
import math
import os
import re
import statistics
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import pandas as pd
import requests

logger = logging.getLogger(__name__)

TAIWAN_TZ = ZoneInfo("Asia/Taipei")
REQUEST_TIMEOUT = 20

GEN_URL = "https://service.taipower.com.tw/data/opendata/apply/file/d006001/001.json"
SUMMARY_URL = "https://service.taipower.com.tw/data/opendata/apply/file/d006020/001.json"
DAILY_URL = "https://service.taipower.com.tw/data/opendata/apply/file/d006005/001.csv"

PARQUET_PATH = Path(__file__).resolve().parent / "taiwan.parquet"

GROUPS = (
    ("gas", "燃氣"),
    ("coal", "燃煤"),
    ("wind", "風力"),
    ("solar", "太陽能"),
    ("hydro", "水力"),
    ("nuclear", "核能"),
    ("cogen", "汽電共生"),
    ("storage", "儲能"),
    ("other", "其他"),
)
GROUP_KEYS = [key for key, _ in GROUPS]
GROUP_LABELS = dict(GROUPS)
PARQUET_COLUMNS = ["load_gw"] + GROUP_KEYS

PROBLEM_GEN = "無法更新各機組發電資料。"
PROBLEM_SUMMARY = "無法更新即時負載與尖峰預測。"
PROBLEM_DAILY = "無法更新過去一年每日尖峰紀錄。"

_HTML_TAG_RE = re.compile(r"<[^>]*>")
_ROC_DATE_RE = re.compile(
    r"^\s*(\d{2,4})[./-](\d{1,2})[./-](\d{1,2})(?:\([^)]*\))?(?:\s*(\d{1,2}):(\d{2})(?::(\d{2}))?)?\s*$"
)


def parse_float(raw: Any) -> Optional[float]:
    """Parse a finite float from text or number; return None for N/A or invalid text."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) else None
    text = str(raw).strip().replace(",", "")
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def wan_kw_to_gw(raw: Any) -> Optional[float]:
    """Convert wan kW (10 MW) to GW."""
    val = parse_float(raw)
    if val is None:
        return None
    return round(val / 100.0, 3)


def strip_html(text: Any) -> str:
    """Remove HTML tags left in Taipower text fields."""
    return _HTML_TAG_RE.sub("", str(text or "")).strip()


def classify_unit_type(raw_type: Any) -> Optional[str]:
    """Map Taipower unit type to a group key, or None for charging storage."""
    cleaned = strip_html(raw_type)
    if not cleaned:
        return "other"
    if "儲能負載" in cleaned or "抽蓄負載" in cleaned or "Storage System Load" in cleaned:
        return None
    if cleaned.startswith(("燃氣", "民營電廠-燃氣")):
        return "gas"
    if cleaned.startswith(("燃煤", "民營電廠-燃煤")):
        return "coal"
    if cleaned.startswith("風力"):
        return "wind"
    if cleaned.startswith("太陽能"):
        return "solar"
    if cleaned.startswith("水力"):
        return "hydro"
    if cleaned.startswith("核能"):
        return "nuclear"
    if cleaned.startswith("汽電共生"):
        return "cogen"
    if cleaned.startswith(("儲能", "抽蓄發電")):
        return "storage"
    return "other"


def parse_roc_date(raw: Any) -> Optional[date]:
    """Parse an ROC date like '115.12.23' (or AD date) into a date object."""
    text = str(raw or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{8}", text):
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    match = _ROC_DATE_RE.match(text)
    if not match:
        return None
    year_num, month_num, day_num = int(match.group(1)), int(match.group(2)), int(match.group(3))
    year = year_num + 1911 if year_num < 1911 else year_num
    try:
        return date(year, month_num, day_num)
    except ValueError:
        return None


def parse_roc_datetime(raw: Any) -> Optional[datetime]:
    """Parse an ROC datetime like '115.12.24(四)01:00' into Taiwan-time datetime."""
    text = str(raw or "").strip()
    if not text:
        return None
    match = _ROC_DATE_RE.match(text)
    if not match:
        return None
    year_num, month_num, day_num = int(match.group(1)), int(match.group(2)), int(match.group(3))
    year = year_num + 1911 if year_num < 1911 else year_num
    hour = int(match.group(4)) if match.group(4) is not None else 0
    minute = int(match.group(5)) if match.group(5) is not None else 0
    second = int(match.group(6)) if match.group(6) is not None else 0
    try:
        return datetime(year, month_num, day_num, hour, minute, second, tzinfo=TAIWAN_TZ)
    except ValueError:
        return None


def parse_taipower_datetime(raw: Any) -> Optional[datetime]:
    """Parse ISO DateTime from d006001 into a Taiwan-time datetime."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return parse_roc_datetime(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TAIWAN_TZ)
    return dt.astimezone(TAIWAN_TZ)


def decode_utf8_bom(content: bytes) -> str:
    """Decode bytes using UTF-8, stripping any UTF-8 BOM."""
    return content.decode("utf-8-sig")


def parse_generation_payload(payload: dict) -> dict:
    """Parse d006001 JSON into timestamp and grouped output in GW."""
    dt = parse_taipower_datetime(payload.get("DateTime"))
    if dt is None:
        raise ValueError("Missing or invalid DateTime in generation payload")

    rows = payload.get("aaData")
    if not isinstance(rows, list):
        raise ValueError("Missing aaData list in generation payload")

    totals_mw = {key: 0.0 for key in GROUP_KEYS}
    for row in rows:
        if not isinstance(row, dict):
            continue
        unit_name = str(row.get("機組名稱", ""))
        if "小計" in unit_name:
            continue
        group = classify_unit_type(row.get("機組類型"))
        if group is None:
            continue
        mw = parse_float(row.get("淨發電量(MW)"))
        if mw is None:
            continue
        if group == "storage" and mw < 0:
            continue
        totals_mw[group] += mw

    groups_gw = {key: round(totals_mw[key] / 1000.0, 4) for key in GROUP_KEYS}
    total_gw = round(sum(totals_mw.values()) / 1000.0, 3)
    return {
        "time": dt,
        "groups_gw": groups_gw,
        "total_gw": total_gw,
    }


def parse_summary_payload(payload: dict) -> dict:
    """Parse d006020 JSON into current load, today's forecast, and yesterday's peak."""
    records = payload.get("records")
    if not isinstance(records, list) or not records:
        raise ValueError("Missing records list in summary payload")

    merged: dict[str, Any] = {}
    for item in records:
        if isinstance(item, dict):
            merged.update(item)

    publish_dt = parse_roc_datetime(merged.get("publish_time"))
    yday_date = parse_roc_date(merged.get("yday_date"))

    curr_load_gw = wan_kw_to_gw(merged.get("curr_load"))
    fore_peak_gw = wan_kw_to_gw(merged.get("fore_peak_dema_load"))
    fore_resv_rate = parse_float(merged.get("fore_peak_resv_rate"))

    if curr_load_gw is None and fore_peak_gw is None:
        raise ValueError("Summary payload contains no usable load values")

    return {
        "curr_load_gw": curr_load_gw,
        "curr_util_rate": parse_float(merged.get("curr_util_rate")),
        "publish_time": publish_dt,
        "forecast": {
            "peak_gw": fore_peak_gw,
            "max_supply_gw": wan_kw_to_gw(merged.get("fore_maxi_sply_capacity")),
            "reserve_gw": wan_kw_to_gw(merged.get("fore_peak_resv_capacity")),
            "reserve_rate": round(fore_resv_rate, 2) if fore_resv_rate is not None else None,
            "hour_range": str(merged.get("fore_peak_hour_range") or "").strip() or None,
            "indicator": str(merged.get("fore_peak_resv_indicator") or "").strip() or None,
            "publish_time": publish_dt.isoformat() if publish_dt else None,
        },
        "yesterday": {
            "date": yday_date.isoformat() if yday_date else None,
            "peak_gw": wan_kw_to_gw(merged.get("yday_peak_dema_load")),
            "reserve_rate": (
                round(val, 2)
                if (val := parse_float(merged.get("yday_peak_resv_rate"))) is not None
                else None
            ),
        },
    }


def parse_daily_csv(text: str) -> list[dict]:
    """Parse d006005 CSV text into sorted daily records."""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("Empty daily CSV")

    by_date: dict[str, dict] = {}
    for raw_row in reader:
        row = {(k.strip().lstrip("\ufeff") if k else ""): v for k, v in raw_row.items()}
        day = parse_roc_date(row.get("日期"))
        if day is None:
            continue
        peak = parse_float(row.get("尖峰負載(萬瓩)"))
        if peak is None:
            continue
        resv_rate = parse_float(row.get("備轉容量率(%)"))
        iso_day = day.isoformat()
        by_date[iso_day] = {
            "date": iso_day,
            "peak_gw": peak / 100.0,
            "reserve_rate": round(resv_rate, 2) if resv_rate is not None else None,
        }

    if not by_date:
        raise ValueError("Daily CSV contained no valid rows")

    # The column is headed wan kW, but the file carries a tenth of that: 317.06
    # for 30 November 2026, a day of 31.7 GW. Taiwan's daily peak lies between
    # 20 and 45 GW, so the size of the figures tells which of the two it is.
    size = 10 if statistics.median(row["peak_gw"] for row in by_date.values()) < 10 else 1
    for row in by_date.values():
        row["peak_gw"] = round(row["peak_gw"] * size, 3)

    return [by_date[k] for k in sorted(by_date)]


def compute_month_comparison(all_daily: list[dict]) -> Optional[dict]:
    """Compare newest month's daily peaks with the same month one year earlier."""
    if not all_daily:
        return None
    newest_date = all_daily[-1]["date"]
    newest_year = int(newest_date[:4])
    newest_month = int(newest_date[5:7])
    latest_ym = f"{newest_year:04d}-{newest_month:02d}"
    prev_ym = f"{newest_year - 1:04d}-{newest_month:02d}"

    latest_peaks = [r["peak_gw"] for r in all_daily if r["date"].startswith(latest_ym)]
    # A month that is not over yet is compared with the same days of last year.
    # The file ends on the last day of a month, except for such a month.
    last_day = newest_date[8:]
    whole = int(last_day) == calendar.monthrange(newest_year, newest_month)[1]
    prev_peaks = [r["peak_gw"] for r in all_daily
                  if r["date"].startswith(prev_ym) and (whole or r["date"][8:] <= last_day)]
    if not latest_peaks or not prev_peaks:
        return None

    return {
        "latest_month": latest_ym,
        "prev_year_month": prev_ym,
        "latest_avg_peak_gw": round(sum(latest_peaks) / len(latest_peaks), 2),
        "prev_year_avg_peak_gw": round(sum(prev_peaks) / len(prev_peaks), 2),
        "latest_max_peak_gw": round(max(latest_peaks), 2),
        "prev_year_max_peak_gw": round(max(prev_peaks), 2),
        "latest_days": len(latest_peaks),
        "prev_year_days": len(prev_peaks),
    }


def format_groups_list(groups_gw: dict[str, float]) -> tuple[list[dict], float]:
    """Return groups sorted largest first with GW values and percentage shares."""
    total = sum(max(0.0, float(groups_gw.get(k, 0.0) or 0.0)) for k in GROUP_KEYS)
    items = []
    for idx, (key, label) in enumerate(GROUPS):
        gw = max(0.0, float(groups_gw.get(key, 0.0) or 0.0))
        share = round((gw / total) * 100.0, 1) if total > 0 else 0.0
        items.append((idx, {"key": key, "label": label, "gw": round(gw, 3), "share": share}))
    items.sort(key=lambda pair: (-pair[1]["gw"], pair[0]))
    return [item for _, item in items], round(total, 3)


def _fetch_bytes(url: str) -> bytes:
    response = requests.get(url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.content


class TaiwanStore:
    """In-memory latest snapshot + parquet log for Taipower data."""

    def __init__(self, parquet_path: Path = PARQUET_PATH):
        self.parquet_path = Path(parquet_path)
        self._lock = threading.Lock()
        self._last_gen: Optional[dict] = None
        self._last_summary: Optional[dict] = None
        self._daily_all: list[dict] = []
        self._daily_fetched_day: Optional[date] = None
        self._problems: dict[str, str] = {}
        self._last_refresh_at: Optional[datetime] = None
        self._refresh_in_progress: bool = False

    def set_refresh_in_progress(self, value: bool) -> None:
        with self._lock:
            self._refresh_in_progress = value

    def _read_parquet_unlocked(self) -> pd.DataFrame:
        if not self.parquet_path.exists():
            return pd.DataFrame(columns=PARQUET_COLUMNS)
        try:
            df = pd.read_parquet(self.parquet_path)
        except Exception as exc:
            logger.warning("Could not read %s: %s", self.parquet_path, exc)
            return pd.DataFrame(columns=PARQUET_COLUMNS)
        if df.empty:
            return pd.DataFrame(columns=PARQUET_COLUMNS)
        if not isinstance(df.index, pd.DatetimeIndex):
            if "timestamp" in df.columns:
                df = df.set_index("timestamp")
            else:
                return pd.DataFrame(columns=PARQUET_COLUMNS)
        df.index = pd.to_datetime(df.index, utc=True, errors="coerce")
        df = df[df.index.notna()]
        df.index.name = "timestamp"
        for col in PARQUET_COLUMNS:
            if col not in df.columns:
                df[col] = float("nan")
        df = df[PARQUET_COLUMNS]
        df = df[~df.index.duplicated(keep="last")].sort_index()
        return df

    def _upsert_reading_unlocked(self, dt: datetime, load_gw: float, groups_gw: dict[str, float]) -> None:
        ts_utc = pd.Timestamp(dt).tz_convert("UTC")
        row_data = {"load_gw": float(load_gw)}
        for key in GROUP_KEYS:
            row_data[key] = float(groups_gw.get(key, 0.0))

        new_df = pd.DataFrame([row_data], index=pd.DatetimeIndex([ts_utc], name="timestamp"))
        existing = self._read_parquet_unlocked()
        if existing.empty:
            combined = new_df
        else:
            combined = pd.concat([existing, new_df])
            combined = combined[~combined.index.duplicated(keep="last")].sort_index()

        self.parquet_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=str(self.parquet_path.parent), suffix=".parquet.tmp")
        os.close(fd)
        try:
            combined.to_parquet(tmp_path)
            os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, self.parquet_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    def refresh(
        self,
        fetcher: Callable[[str], bytes] = _fetch_bytes,
        now: Optional[datetime] = None,
    ) -> bool:
        """Fetch Taipower sources independently; keep last good values on failure."""
        now_tw = now.astimezone(TAIWAN_TZ) if now is not None else datetime.now(TAIWAN_TZ)

        with self._lock:
            need_daily = (self._daily_fetched_day != now_tw.date()) or not self._daily_all

        gen_result: Optional[dict] = None
        gen_ok = False
        try:
            raw = fetcher(GEN_URL)
            gen_result = parse_generation_payload(json.loads(decode_utf8_bom(raw)))
            gen_ok = True
        except Exception as exc:
            logger.warning("Taiwan generation fetch failed: %s", exc)

        summary_result: Optional[dict] = None
        summary_ok = False
        try:
            raw = fetcher(SUMMARY_URL)
            summary_result = parse_summary_payload(json.loads(decode_utf8_bom(raw)))
            summary_ok = True
        except Exception as exc:
            logger.warning("Taiwan summary fetch failed: %s", exc)

        daily_result: Optional[list[dict]] = None
        daily_ok = True
        if need_daily:
            daily_ok = False
            try:
                raw = fetcher(DAILY_URL)
                daily_result = parse_daily_csv(decode_utf8_bom(raw))
                daily_ok = True
            except Exception as exc:
                logger.warning("Taiwan daily history fetch failed: %s", exc)

        with self._lock:
            if gen_ok and gen_result is not None:
                self._last_gen = gen_result
                self._problems.pop("gen", None)
            else:
                self._problems["gen"] = PROBLEM_GEN

            if summary_ok and summary_result is not None:
                self._last_summary = summary_result
                self._problems.pop("summary", None)
            else:
                self._problems["summary"] = PROBLEM_SUMMARY

            if need_daily:
                if daily_ok and daily_result is not None:
                    self._daily_all = daily_result
                    self._daily_fetched_day = now_tw.date()
                    self._problems.pop("daily", None)
                else:
                    self._problems["daily"] = PROBLEM_DAILY

            if gen_ok and gen_result is not None:
                load_gw = (
                    summary_result["curr_load_gw"]
                    if summary_ok and summary_result and summary_result.get("curr_load_gw") is not None
                    # Generation is some 8% above the demand (pumping, the plants' own use).
                    else None
                )
                try:
                    self._upsert_reading_unlocked(
                        gen_result["time"],
                        load_gw,
                        gen_result["groups_gw"],
                    )
                except Exception as exc:
                    logger.warning("Failed to write %s: %s", self.parquet_path, exc)

            if gen_ok or summary_ok or (need_daily and daily_ok):
                self._last_refresh_at = now_tw

        return gen_ok and summary_ok and daily_ok

    def _latest_reading_unlocked(self, df: pd.DataFrame) -> Optional[dict]:
        gen = self._last_gen
        summary = self._last_summary

        if gen is not None:
            groups, total_gw = format_groups_list(gen["groups_gw"])
            load_gw = None
            reading_dt = gen["time"]
            if summary is not None and summary.get("curr_load_gw") is not None:
                pub = summary.get("publish_time")
                if pub is None or pub >= reading_dt - timedelta(minutes=30):
                    load_gw = summary["curr_load_gw"]
                    if pub is not None and pub > reading_dt:
                        reading_dt = pub
            return {
                "time": reading_dt.isoformat(),
                "load_gw": round(float(load_gw), 3) if load_gw is not None else None,
                "generation_time": gen["time"].isoformat(),
                "total_generation_gw": total_gw,
                "groups": groups,
            }

        if not df.empty:
            last_ts = generation_ts = df.index.max().to_pydatetime().astimezone(TAIWAN_TZ)
            row = df.iloc[-1]
            groups_gw = {k: (float(row[k]) if pd.notna(row[k]) else 0.0) for k in GROUP_KEYS}
            groups, total_gw = format_groups_list(groups_gw)
            load_val = float(row["load_gw"]) if pd.notna(row["load_gw"]) else None
            if summary is not None and summary.get("curr_load_gw") is not None:
                pub = summary.get("publish_time")
                if pub is not None and pub > last_ts:
                    load_val = summary["curr_load_gw"]
                    last_ts = pub
            return {
                "time": last_ts.isoformat(),
                "load_gw": round(load_val, 3) if load_val is not None else None,
                "generation_time": generation_ts.isoformat(),
                "total_generation_gw": total_gw,
                "groups": groups,
            }

        if summary is not None and summary.get("curr_load_gw") is not None:
            pub = summary.get("publish_time")
            return {
                "time": pub.isoformat() if pub else None,
                "load_gw": round(float(summary["curr_load_gw"]), 3),
                "total_generation_gw": None,
                "groups": [],
            }

        return None

    def _readings_24h_unlocked(self, df: pd.DataFrame, now_tw: datetime) -> list[dict]:
        if df.empty:
            return []
        cutoff = now_tw - timedelta(hours=24)
        recent = df[df.index >= cutoff]
        readings = []
        for ts, row in recent.iterrows():
            load_val = row["load_gw"]
            if pd.isna(load_val):
                continue
            readings.append({
                "time": ts.to_pydatetime().astimezone(TAIWAN_TZ).isoformat(),
                "load_gw": round(float(load_val), 3),
            })
        return readings

    def get_payload(self, now: Optional[datetime] = None) -> dict:
        """Build the JSON response for GET /api/v1/taiwan."""
        now_tw = now.astimezone(TAIWAN_TZ) if now is not None else datetime.now(TAIWAN_TZ)
        with self._lock:
            df = self._read_parquet_unlocked()
            latest = self._latest_reading_unlocked(df)
            readings_24h = self._readings_24h_unlocked(df, now_tw)
            # "Today" and "yesterday" in the summary count from the day it was published.
            summary = self._last_summary
            published = summary.get("publish_time") if summary else None
            if published is not None and published.astimezone(TAIWAN_TZ).date() != now_tw.date():
                summary = None
            forecast = dict(summary["forecast"]) if summary else None
            yesterday = dict(summary["yesterday"]) if summary else None
            daily_history = list(self._daily_all[-365:])
            month_comparison = compute_month_comparison(self._daily_all)
            problems = [
                self._problems[k]
                for k in ("gen", "summary", "daily")
                if k in self._problems
            ]
            updated_at = self._last_refresh_at.isoformat() if self._last_refresh_at else None
            refresh_in_progress = self._refresh_in_progress

        age_minutes = None
        if latest and latest.get("time"):
            try:
                latest_dt = datetime.fromisoformat(latest["time"])
                age_sec = max(0.0, (now_tw - latest_dt).total_seconds())
                age_minutes = round(age_sec / 60.0, 1)
            except ValueError:
                pass

        return {
            "timezone": "Asia/Taipei",
            "updated_at": updated_at,
            "age_minutes": age_minutes,
            "refresh_in_progress": refresh_in_progress,
            "latest": latest,
            "forecast": forecast,
            "yesterday": yesterday,
            "readings_24h": readings_24h,
            "daily_history": daily_history,
            "month_comparison": month_comparison,
            "problems": problems,
        }

    def health_status(self, now: Optional[datetime] = None) -> dict:
        """Report Taiwan data availability and age for GET /health."""
        now_tw = now.astimezone(TAIWAN_TZ) if now is not None else datetime.now(TAIWAN_TZ)
        with self._lock:
            df = self._read_parquet_unlocked()
            latest = self._latest_reading_unlocked(df)
            last_refresh = self._last_refresh_at.isoformat() if self._last_refresh_at else None
            problems = [
                self._problems[k]
                for k in ("gen", "summary", "daily")
                if k in self._problems
            ]

        latest_time = latest.get("time") if latest else None
        age_seconds = None
        age_minutes = None
        if latest_time:
            try:
                latest_dt = datetime.fromisoformat(latest_time)
                age_seconds = max(0, int((now_tw - latest_dt).total_seconds()))
                age_minutes = round(age_seconds / 60.0, 1)
            except ValueError:
                pass

        return {
            "data_available": latest is not None,
            "latest_time": latest_time,
            "age_seconds": age_seconds,
            "age_minutes": age_minutes,
            "last_refresh_at": last_refresh,
            "problems": problems,
        }


store = TaiwanStore()


def refresh(fetcher: Callable[[str], bytes] = _fetch_bytes, now: Optional[datetime] = None) -> bool:
    return store.refresh(fetcher=fetcher, now=now)


def get_payload(now: Optional[datetime] = None) -> dict:
    return store.get_payload(now=now)


def health_status(now: Optional[datetime] = None) -> dict:
    return store.health_status(now=now)
