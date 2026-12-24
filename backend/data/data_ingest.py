"""
Fetch GB demand and carbon intensity, then write hourly demand.parquet.

NESO national demand lags 24-28 hours. Elexon half-hourly outturn fills
every half hour after the last NESO reading. NESO wins on overlap.
"""

import os
import sys
import logging
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import requests
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def fetch_with_retry(fetch_fn, retries=3, delay=5):
    """Call fetch_fn, retrying up to `retries` times on failure."""
    for attempt in range(1, retries + 1):
        try:
            return fetch_fn()
        except Exception as e:
            logger.warning(f"Attempt {attempt}/{retries} failed: {e}")
            if attempt < retries:
                time.sleep(delay)
    raise RuntimeError(f"All {retries} attempts failed.")


OUTPUT_DIR = str(Path(__file__).resolve().parent)
PARQUET_PATH = os.path.join(OUTPUT_DIR, "demand.parquet")
REQUEST_TIMEOUT = 30
UK_TZ = ZoneInfo("Europe/London")
MIN_OVERWRITE_ROWS = 48

NESO_RESOURCE_ID = "177f6fa4-ae49-4182-81ea-0c6b35f26ca6"
NESO_API_URL = "https://api.neso.energy/api/3/action/datastore_search"
ELEXON_API_URL = "https://data.elexon.co.uk/bmrs/api/v1/demand/outturn"
CARBON_API_URL_BASE = "https://api.carbonintensity.org.uk/intensity"


def fetch_carbon_intensity(start_time, end_time):
    # Carbon Intensity API allows at most 14 days per request.
    # Extend by 30 minutes so the half hour starting at end_time is included.
    records = []
    chunk_start = start_time
    query_end = end_time + timedelta(minutes=30)
    limit_delta = timedelta(days=14)

    while chunk_start < query_end:
        chunk_end = min(chunk_start + limit_delta, query_end)
        start_str = chunk_start.strftime("%Y-%m-%dT%H:%MZ")
        end_str = chunk_end.strftime("%Y-%m-%dT%H:%MZ")
        url = f"{CARBON_API_URL_BASE}/{start_str}/{end_str}"

        headers = {"Accept": "application/json"}
        try:
            response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else "Unknown"
            logger.error(f"Carbon Intensity API HTTP error: status_code={status_code}, error={e}")
            raise

        data = response.json().get("data", [])
        for item in data:
            intensity = item.get("intensity") or {}
            if "from" not in item:
                continue
            records.append({
                "timestamp": item["from"],
                "intensity_actual": intensity.get("actual"),
                "intensity_forecast": intensity.get("forecast"),
            })
        chunk_start = chunk_end

    df_carbon = pd.DataFrame(records)
    if not df_carbon.empty:
        df_carbon["timestamp"] = pd.to_datetime(df_carbon["timestamp"], utc=True)
        df_carbon.drop_duplicates(subset=["timestamp"], inplace=True)
        df_carbon.set_index("timestamp", inplace=True)
        df_carbon.sort_index(inplace=True)
    return df_carbon


def _parse_settlement_date(raw_date: str) -> datetime:
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(raw_date, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized SETTLEMENT_DATE format: {raw_date!r}")


def fetch_neso_demand(limit=500):
    params = {
        "resource_id": NESO_RESOURCE_ID,
        "limit": limit,
        "sort": "_id desc",
        "filters": '{"FORECAST_ACTUAL_INDICATOR": "A"}',
    }
    try:
        response = requests.get(NESO_API_URL, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    except requests.exceptions.HTTPError as e:
        status_code = e.response.status_code if e.response is not None else "Unknown"
        logger.error(f"NESO API HTTP error: status_code={status_code}, error={e}")
        raise

    payload = response.json()
    if payload.get("success") is False or "result" not in payload:
        raise ValueError(f"NESO API returned an unsuccessful payload: {payload.get('error', 'missing result')}")
    records = payload["result"].get("records", [])

    # Settlement dates and periods are UK local time: 48 periods normally,
    # 46 on the spring clock-change day, 50 on the autumn clock-change day.
    parsed_records = []
    for r in records:
        try:
            dt = _parse_settlement_date(str(r["SETTLEMENT_DATE"]))
            period_offset = int(r["SETTLEMENT_PERIOD"]) - 1
        except (KeyError, TypeError, ValueError) as e:
            logger.warning(f"Skipping malformed NESO record: {e}")
            continue

        midnight_uk = datetime(dt.year, dt.month, dt.day, 0, 0, tzinfo=UK_TZ)
        record_time = midnight_uk.astimezone(timezone.utc) + timedelta(minutes=30 * period_offset)

        nd_val = r.get("ND")
        try:
            demand_mw = float(nd_val) if nd_val is not None and nd_val != "" else None
        except (TypeError, ValueError):
            demand_mw = None

        parsed_records.append({
            "timestamp": record_time,
            "national_demand_mw": demand_mw,
        })

    df_neso = pd.DataFrame(parsed_records)
    if not df_neso.empty:
        df_neso.set_index("timestamp", inplace=True)
        df_neso = df_neso[~df_neso.index.duplicated(keep="last")]
        df_neso.sort_index(inplace=True)
    return df_neso


def fetch_elexon_demand(date_from: str, date_to: str) -> pd.DataFrame:
    """Half-hourly GB demand outturn from Elexon, in MW, indexed by startTime."""
    params = {
        "settlementDateFrom": date_from,
        "settlementDateTo": date_to,
        "format": "json",
    }
    response = requests.get(ELEXON_API_URL, params=params, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    records = response.json().get("data") or []

    parsed = []
    for item in records:
        start = item.get("startTime")
        raw = item.get("initialDemandOutturn")
        if not start:
            continue
        try:
            demand_mw = float(raw) if raw is not None and raw != "" else None
        except (TypeError, ValueError):
            demand_mw = None
        parsed.append({"timestamp": start, "national_demand_mw": demand_mw})

    df = pd.DataFrame(parsed)
    if df.empty:
        return df
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.dropna(subset=["timestamp"])
    df.set_index("timestamp", inplace=True)
    df = df[~df.index.duplicated(keep="last")]
    df.sort_index(inplace=True)
    return df


def _utc_index(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    out = df.copy()
    if out.index.tz is None:
        out.index = out.index.tz_localize("UTC")
    else:
        out.index = out.index.tz_convert("UTC")
    return out


def fill_after_neso(df_neso: pd.DataFrame, df_elexon: pd.DataFrame) -> pd.DataFrame:
    """Keep NESO wherever it exists; add Elexon half hours after the last NESO reading."""
    if df_elexon is None or df_elexon.empty:
        return df_neso
    last_neso = df_neso.index.max()
    extra = df_elexon.loc[df_elexon.index > last_neso, ["national_demand_mw"]]
    if extra.empty:
        return df_neso
    combined = pd.concat([df_neso, extra])
    combined = combined[~combined.index.duplicated(keep="first")]
    combined.sort_index(inplace=True)
    return combined


def calculate_fetch_limit(now: Optional[datetime] = None):
    """Fetch about 8 weeks of half-hourly records, and at least month-to-date."""
    if now is None:
        now = datetime.now(timezone.utc)
    days_needed = max(56, now.day)
    if now.day <= 3:
        prev_month_days = (now.replace(day=1) - timedelta(days=1)).day
        days_needed = max(days_needed, prev_month_days + now.day)
    return (days_needed + 2) * 48 + 2


def _drop_incomplete_last_hour(df_half: pd.DataFrame, df_hourly: pd.DataFrame) -> pd.DataFrame:
    """Drop the last hour when only one of its two half hours is present."""
    if df_hourly.empty:
        return df_hourly
    last_hour = df_hourly.index.max()
    halves = df_half["national_demand_mw"].resample("1h").count()
    if int(halves.get(last_hour, 0)) < 2:
        return df_hourly.iloc[:-1]
    return df_hourly


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    limit = calculate_fetch_limit()
    logger.info(f"Fetching NESO demand (limit={limit})")
    try:
        df_neso = fetch_with_retry(lambda: fetch_neso_demand(limit=limit))
    except RuntimeError as e:
        logger.error(f"NESO fetch failed after retries: {e}")
        sys.exit(1)

    if df_neso.empty:
        logger.error("NESO returned empty dataset.")
        sys.exit(1)

    df_neso = _utc_index(df_neso)
    df_demand = df_neso
    last_neso = df_neso.index.max()
    date_from = last_neso.tz_convert(UK_TZ).strftime("%Y-%m-%d")
    date_to = datetime.now(UK_TZ).strftime("%Y-%m-%d")
    try:
        df_elexon = _utc_index(fetch_elexon_demand(date_from, date_to))
        df_demand = fill_after_neso(df_neso, df_elexon)
        added = len(df_demand) - len(df_neso)
        logger.info(f"Elexon filled {added} half hours after {last_neso}")
    except Exception as e:
        logger.warning(f"Elexon fetch failed; continuing with NESO only: {e}")

    start_time = df_demand.index.min()
    end_time = df_demand.index.max()

    logger.info(f"Fetching Carbon Intensity data from {start_time} to {end_time}")
    try:
        df_carbon = fetch_with_retry(lambda: fetch_carbon_intensity(start_time, end_time))
    except RuntimeError as e:
        logger.error(f"Carbon Intensity fetch failed after retries: {e}")
        sys.exit(1)

    if df_carbon.empty:
        logger.error("Failed to fetch Carbon data for the given range.")
        sys.exit(1)

    logger.info(f"Demand index range: {df_demand.index.min()} to {df_demand.index.max()}")
    logger.info(f"Carbon intensity index range: {df_carbon.index.min()} to {df_carbon.index.max()}")

    logger.info("Merging and aligning datasets")
    df_carbon = _utc_index(df_carbon)
    df_merged = df_demand.join(df_carbon, how="left")
    df_merged["intensity"] = df_merged["intensity_actual"].fillna(df_merged["intensity_forecast"])

    # One of the two half hours without a figure takes the other one's. Otherwise the
    # hour would divide the carbon of one half by the demand of both.
    df_merged["intensity"] = df_merged["intensity"].fillna(
        df_merged["intensity"].resample("1h").transform("mean"))

    # GW * gCO2/kWh is numerically tonnes of CO2 per hour.
    df_merged["demand_gw"] = df_merged["national_demand_mw"] / 1000.0
    df_merged["carbon_t"] = df_merged["demand_gw"] * df_merged["intensity"]

    logger.info("Resampling to 1-hour intervals")
    df_final = df_merged[["demand_gw", "carbon_t"]].resample("1h").mean()
    df_final = _drop_incomplete_last_hour(df_merged, df_final)
    df_final.dropna(how="all", inplace=True)

    if df_final.empty:
        logger.warning("No overlapping data found after merge and resampling.")
        sys.exit(1)

    if os.path.exists(PARQUET_PATH):
        try:
            existing = pd.read_parquet(PARQUET_PATH)
            existing_rows = len(existing)
            existing_latest = (
                pd.to_datetime(existing.index.max(), utc=True)
                if existing_rows and isinstance(existing.index, pd.DatetimeIndex)
                else None
            )
        except Exception:
            existing_rows = 0
            existing_latest = None
        if existing_rows >= MIN_OVERWRITE_ROWS:
            new_rows = len(df_final)
            new_latest = pd.to_datetime(df_final.index.max(), utc=True)
            expected_hours = max(MIN_OVERWRITE_ROWS, int((limit // 2) * 0.6))
            refuse = (
                new_rows < MIN_OVERWRITE_ROWS
                or (existing_latest is not None and new_latest < existing_latest)
                or (new_rows < existing_rows and new_rows < expected_hours)
            )
            if refuse:
                logger.error(
                    f"Refusing to overwrite {existing_rows} existing rows with {new_rows} rows "
                    f"(latest existing={existing_latest}, latest new={new_latest})."
                )
                sys.exit(1)

    logger.info(f"Saving {len(df_final)} records to {PARQUET_PATH}")
    fd, tmp_path = tempfile.mkstemp(dir=OUTPUT_DIR, suffix=".parquet.tmp")
    os.close(fd)
    try:
        df_final.to_parquet(tmp_path)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, PARQUET_PATH)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


if __name__ == "__main__":
    main()
