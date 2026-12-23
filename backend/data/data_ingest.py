"""
Data ingestion pipeline — fetches live data from two UK government APIs and
merges them into a single hourly Parquet file for the ML model and API layer.

Sources:
    1. NESO National Grid (resource 177f6fa4) — half-hourly national electricity demand
    2. Carbon Intensity API — half-hourly grid carbon intensity (gCO2/kWh)

Output:
    backend/data/historical_data.parquet  (columns: energy_draw_kwh, carbon_emissions_kg)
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

# Set up simple logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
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

# Constants
OUTPUT_DIR = str(Path(__file__).resolve().parent)
PARQUET_PATH = os.path.join(OUTPUT_DIR, "historical_data.parquet")
REQUEST_TIMEOUT = 30
UK_TZ = ZoneInfo("Europe/London")
MIN_OVERWRITE_ROWS = 48  # Refuse to replace a healthy dataset with a partial-outage snippet

NESO_RESOURCE_ID = "177f6fa4-ae49-4182-81ea-0c6b35f26ca6" # Demand Data Update (live, daily updated)
NESO_API_URL = "https://api.neso.energy/api/3/action/datastore_search"

CARBON_API_URL_BASE = "https://api.carbonintensity.org.uk/intensity"

def fetch_carbon_intensity(start_time, end_time):
    # Carbon Intensity API restricts query range to 14 days.
    # We chunk the time range into 14-day intervals and extend by 30 minutes so
    # the half-hour settlement period starting at end_time is included.
    records = []
    chunk_start = start_time
    query_end = end_time + timedelta(minutes=30)
    limit_delta = timedelta(days=14)
    
    while chunk_start < query_end:
        chunk_end = min(chunk_start + limit_delta, query_end)
        start_str = chunk_start.strftime("%Y-%m-%dT%H:%MZ")
        end_str = chunk_end.strftime("%Y-%m-%dT%H:%MZ")
        url = f"{CARBON_API_URL_BASE}/{start_str}/{end_str}"
        
        headers = {'Accept': 'application/json'}
        try:
            response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else "Unknown"
            logger.error(f"Carbon Intensity API HTTP error: status_code={status_code}, error={e}")
            raise
            
        data = response.json().get('data', [])
        for item in data:
            intensity = item.get('intensity') or {}
            if 'from' not in item:
                continue
            records.append({
                'timestamp': item['from'],
                'intensity_actual': intensity.get('actual'),
                'intensity_forecast': intensity.get('forecast')
            })
        chunk_start = chunk_end
        
    df_carbon = pd.DataFrame(records)
    if not df_carbon.empty:
        df_carbon['timestamp'] = pd.to_datetime(df_carbon['timestamp'], utc=True)
        df_carbon.drop_duplicates(subset=['timestamp'], inplace=True)
        df_carbon.set_index('timestamp', inplace=True)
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
        'resource_id': NESO_RESOURCE_ID,
        'limit': limit,
        'sort': '_id desc',
        'filters': '{"FORECAST_ACTUAL_INDICATOR": "A"}'  # Actuals only, exclude future forecasts
    }
    try:
        response = requests.get(NESO_API_URL, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    except requests.exceptions.HTTPError as e:
        status_code = e.response.status_code if e.response is not None else "Unknown"
        logger.error(f"NESO API HTTP error: status_code={status_code}, error={e}")
        raise

    payload = response.json()
    if payload.get('success') is False or 'result' not in payload:
        raise ValueError(f"NESO API returned an unsuccessful payload: {payload.get('error', 'missing result')}")
    records = payload['result'].get('records', [])
    
    # GB settlement dates and periods are defined in UK local time (Europe/London):
    # 48 periods normally, 46 on spring clock-change day, 50 on autumn clock-change day.
    # Converting local midnight to UTC before adding 30-minute offsets maps every period
    # (including BST and both DST transition days) to its exact UTC start timestamp.
    parsed_records = []
    for r in records:
        try:
            dt = _parse_settlement_date(str(r['SETTLEMENT_DATE']))
            period_offset = int(r['SETTLEMENT_PERIOD']) - 1
        except (KeyError, TypeError, ValueError) as e:
            logger.warning(f"Skipping malformed NESO record: {e}")
            continue

        midnight_uk = datetime(dt.year, dt.month, dt.day, 0, 0, tzinfo=UK_TZ)
        record_time = midnight_uk.astimezone(timezone.utc) + timedelta(minutes=30 * period_offset)
        
        nd_val = r.get('ND')
        try:
            demand_mw = float(nd_val) if nd_val is not None and nd_val != '' else None
        except (TypeError, ValueError):
            demand_mw = None

        parsed_records.append({
            'timestamp': record_time,
            'national_demand_mw': demand_mw
        })
        
    df_neso = pd.DataFrame(parsed_records)
    if not df_neso.empty:
        df_neso.set_index('timestamp', inplace=True)
        df_neso = df_neso[~df_neso.index.duplicated(keep='last')]
        # Sort index because _id desc means reverse chronological
        df_neso.sort_index(inplace=True)
    return df_neso

def calculate_fetch_limit(now: Optional[datetime] = None):
    """Fetch about 8 weeks of half-hourly records, and at least month-to-date."""
    if now is None:
        now = datetime.now(timezone.utc)
    # 8 weeks gives the weekly lag features more history than a single month.
    days_needed = max(56, now.day)
    if now.day <= 3:
        # NESO lags 24-28h, so early in a month the latest actual can still be in the previous month
        prev_month_days = (now.replace(day=1) - timedelta(days=1)).day
        days_needed = max(days_needed, prev_month_days + now.day)
    # +2 days buffer for API lag, +2 periods for 50-period autumn DST day
    return (days_needed + 2) * 48 + 2

def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    limit = calculate_fetch_limit()
    logger.info(f"Fetching NESO Demand data (limit={limit})")
    try:
        df_neso = fetch_with_retry(lambda: fetch_neso_demand(limit=limit))
    except RuntimeError as e:
        logger.error(f"NESO fetch failed after retries: {e}")
        sys.exit(1)

    if df_neso.empty:
        logger.error("NESO returned empty dataset.")
        sys.exit(1)

    # NESO data often lags. Use its date range to fetch Carbon Intensity data.
    start_time = df_neso.index.min()
    end_time = df_neso.index.max()

    logger.info(f"Fetching Carbon Intensity data from {start_time} to {end_time}")
    try:
        df_carbon = fetch_with_retry(lambda: fetch_carbon_intensity(start_time, end_time))
    except RuntimeError as e:
        logger.error(f"Carbon Intensity fetch failed after retries: {e}")
        sys.exit(1)
    
    if df_carbon.empty:
        logger.error("Failed to fetch Carbon data for the given range.")
        sys.exit(1)
        
    logger.info(f"NESO demand index range: {df_neso.index.min()} to {df_neso.index.max()}")
    logger.info(f"Carbon intensity index range: {df_carbon.index.min()} to {df_carbon.index.max()}")
        
    # Keep every demand reading: when the Carbon Intensity API has an outage, only
    # the carbon value is missing for those hours, not the energy value.
    logger.info("Merging and aligning datasets")
    df_merged = df_neso.join(df_carbon, how='left')
    
    # Fill actual intensity with forecast if actual is missing
    df_merged['intensity'] = df_merged['intensity_actual'].fillna(df_merged['intensity_forecast'])
    
    # Compute scaled site power rate (kW, numerically equal to kWh per 1h interval)
    # and demand-weighted carbon emission rate (kgCO2/h) per half-hour BEFORE
    # resampling to 1h. This weights carbon intensity by contemporaneous demand
    # and avoids cross-multiplying mismatched half-hours when one metric is NaN.
    SCALE_FACTOR = 0.00001
    df_merged['energy_draw_kwh'] = df_merged['national_demand_mw'] * 1000 * SCALE_FACTOR
    df_merged['carbon_emissions_kg'] = df_merged['energy_draw_kwh'] * df_merged['intensity'] / 1000.0

    logger.info("Resampling to 1-hour intervals")
    final_cols = ['energy_draw_kwh', 'carbon_emissions_kg']
    df_final = df_merged[final_cols].resample('1h').mean()
    
    # Drop rows where all are NaN
    df_final.dropna(how='all', inplace=True)
    
    if df_final.empty:
        logger.warning("No overlapping data found after merge and resampling.")
        sys.exit(1)

    # Protect a healthy existing dataset from being overwritten by a partial
    # upstream outage or by a smaller/older snapshot.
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

    # Atomic write to Parquet so concurrent API readers never see a partial file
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
