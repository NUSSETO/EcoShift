"""
ML inference module — loads a trained XGBoost model and generates 24-hour
energy + carbon forecasts from the most recent historical data.

Key technique: level-correction bias anchoring.
    After raw model prediction, the bias between the actual h=0 value and the
    predicted h=0 value is computed. A linearly decaying correction is applied
    (100% at h=0, 0% at h=24) to anchor the forecast to current reality
    without retraining. This dramatically reduces the visual gap at the
    actual-to-predicted transition.
"""

import os
import pandas as pd
from pathlib import Path
import joblib

class EnergyForecaster:
    def __init__(self, model_path: str):
        self.model = joblib.load(model_path)
        
    def generate_forecast(self, df_historical: pd.DataFrame) -> dict:
        """
        Takes historical DataFrame and returns a 24-hour forecast conforming to the desired JSON schema.
        df_historical must contain at least the last 48 hours of data.
        """
        if df_historical.empty:
            return {"error": "No historical data available to generate forecast."}
            
        df = df_historical.copy()
        df['datetime'] = pd.to_datetime(df['timestamp'], utc=True, errors='coerce')
        df = df.dropna(subset=['datetime']).sort_values('datetime').drop_duplicates(subset=['datetime'], keep='last').reset_index(drop=True)
        if df.empty:
            return {"error": "No valid historical timestamps available to generate forecast."}
        
        # Calculate base features
        if 'energy_draw' not in df.columns:
            if 'energy_draw_kwh' in df.columns:
                df['energy_draw'] = df['energy_draw_kwh']
            else:
                df['energy_draw'] = df.get('solar_kwh', 0) + df.get('wind_kwh', 0) + df.get('grid_kwh', 0)
        if 'carbon_emissions' not in df.columns:
            if 'carbon_emissions_kg' in df.columns:
                df['carbon_emissions'] = df['carbon_emissions_kg']
            else:
                df['carbon_emissions'] = df.get('grid_kwh', 0) * 0.45
                
        last_time = df['datetime'].max()
        last_ts_str = last_time.strftime("%Y-%m-%dT%H:%M:%SZ")

        def lookup_value(target_dt, col):
            """Return the non-NaN value of `col` closest to target_dt (within 30 min), else most recent valid value."""
            row = df[df['datetime'] == target_dt]
            if not row.empty and pd.notna(row.iloc[0][col]):
                return float(row.iloc[0][col])
            diff = (df['datetime'] - target_dt).abs()
            if diff.min() <= pd.Timedelta(minutes=30):
                nearest_val = df.loc[diff.idxmin(), col]
                if pd.notna(nearest_val):
                    return float(nearest_val)
            # Fall back to the most recent valid observation at or before target_dt, else overall tail
            prior = df.loc[(df['datetime'] <= target_dt) & df[col].notna(), col]
            if not prior.empty:
                return float(prior.iloc[-1])
            valid = df[col].dropna()
            return float(valid.iloc[-1]) if not valid.empty else float('nan')

        def rolling_mean(end_dt, window_hours):
            start_dt = end_dt - pd.Timedelta(hours=window_hours - 1)
            mask = (df['datetime'] >= start_dt) & (df['datetime'] <= end_dt)
            subset = df[mask]

            def _col_mean(col):
                vals = subset[col].dropna()
                if not vals.empty:
                    return float(vals.mean())
                fallback = df[col].dropna().tail(window_hours)
                return float(fallback.mean()) if not fallback.empty else float('nan')

            return _col_mean('energy_draw'), _col_mean('carbon_emissions')

        feature_rows = []
        for h in range(0, 25):
            target_t = last_time + pd.Timedelta(hours=h)

            t1  = target_t - pd.Timedelta(hours=1)
            t6  = target_t - pd.Timedelta(hours=6)
            t24 = target_t - pd.Timedelta(hours=24)
            t48 = target_t - pd.Timedelta(hours=48)

            roll6_e,  roll6_c  = rolling_mean(t1,  6)
            roll12_e, roll12_c = rolling_mean(t1,  12)
            roll24_e, roll24_c = rolling_mean(t24, 24)

            feature_rows.append({
                'hour':             target_t.hour,
                'dayofweek':        target_t.dayofweek,
                'month':            target_t.month,
                'lag_1_energy':     lookup_value(t1,  'energy_draw'),
                'lag_1_carbon':     lookup_value(t1,  'carbon_emissions'),
                'lag_6_energy':     lookup_value(t6,  'energy_draw'),
                'lag_6_carbon':     lookup_value(t6,  'carbon_emissions'),
                'lag_24_energy':    lookup_value(t24, 'energy_draw'),
                'lag_24_carbon':    lookup_value(t24, 'carbon_emissions'),
                'lag_48_energy':    lookup_value(t48, 'energy_draw'),
                'lag_48_carbon':    lookup_value(t48, 'carbon_emissions'),
                'rolling_6_energy':  roll6_e,
                'rolling_6_carbon':  roll6_c,
                'rolling_12_energy': roll12_e,
                'rolling_12_carbon': roll12_c,
                'rolling_24_energy': roll24_e,
                'rolling_24_carbon': roll24_c,
            })

        X_pred = pd.DataFrame(feature_rows)
        preds = self.model.predict(X_pred)

        # ── Level-correction bias anchoring ──────────────────────────────────
        # Compute bias = actual_h0 - predicted_h0 strictly at last_time (h=0)
        # so we never compare an earlier hour's actual against h=0's prediction.
        # Apply a linearly decaying correction: full bias at h=0, zero by h=24.
        last_row = df.iloc[-1]
        energy_bias = (
            float(last_row['energy_draw']) - float(preds[0, 0])
            if pd.notna(last_row['energy_draw']) else 0.0
        )
        carbon_bias = (
            float(last_row['carbon_emissions']) - float(preds[0, 1])
            if pd.notna(last_row['carbon_emissions']) else 0.0
        )

        HORIZON = 24
        for i in range(len(preds)):
            decay = max(0.0, (HORIZON - i) / HORIZON)
            preds[i, 0] = max(0.0, preds[i, 0] + energy_bias * decay)
            preds[i, 1] = max(0.0, preds[i, 1] + carbon_bias * decay)

        # Build JSON Schema Output
        device_id = "site_001"
        timezone = "UTC"
        range_start = (last_time - pd.Timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        range_end = (last_time + pd.Timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        
        timeseries = []
        for h in range(-24, 25):
            target_t = last_time + pd.Timedelta(hours=h)
            ts_str = target_t.strftime("%Y-%m-%dT%H:%M:%SZ")
            
            actual_energy = None
            actual_carbon = None
            if h <= 0:
                actual_row = df[df['datetime'] == target_t]
                if not actual_row.empty:
                    raw_e = actual_row['energy_draw'].values[0]
                    raw_c = actual_row['carbon_emissions'].values[0]
                    if pd.notna(raw_e):
                        actual_energy = round(float(raw_e), 2)
                    if pd.notna(raw_c):
                        actual_carbon = round(float(raw_c), 2)
                    
            pred_energy = None
            pred_carbon = None
            if h >= 0:
                i = h
                if pd.notna(preds[i, 0]):
                    pred_energy = round(float(preds[i, 0]), 2)
                if pd.notna(preds[i, 1]):
                    pred_carbon = round(float(preds[i, 1]), 2)
            
            timeseries.append({
                "timestamp": ts_str,
                "energy_draw": {
                    "actual": actual_energy,
                    "predicted": pred_energy
                },
                "carbon_emissions": {
                    "actual": actual_carbon,
                    "predicted": pred_carbon
                }
            })

        # Safety net: clamp any negative values to 0 (energy/carbon cannot be negative)
        for ts_entry in timeseries:
            for field in ('energy_draw', 'carbon_emissions'):
                if ts_entry[field]['predicted'] is not None and ts_entry[field]['predicted'] < 0:
                    ts_entry[field]['predicted'] = 0.0
                if ts_entry[field]['actual'] is not None and ts_entry[field]['actual'] < 0:
                    ts_entry[field]['actual'] = 0.0
            
        # Active Alerts — read thresholds from shared Settings (fallback to env)
        try:
            from api.config import settings as _settings
            _max_grid = _settings.peak_grid_draw
            _max_carbon = _settings.max_carbon_emissions
        except ImportError:
            _max_grid = float(os.getenv("PEAK_GRID_DRAW", "300.0"))
            _max_carbon = float(os.getenv("MAX_CARBON_EMISSIONS", "60.0"))

        active_alerts = []
        for ts_data in timeseries:
            # Only emit forecast alerts for future timestamps (h > 0); h=0 actuals
            # are evaluated separately by api.alerting.evaluate_thresholds.
            if ts_data["timestamp"] <= last_ts_str:
                continue
            p_energy = ts_data["energy_draw"]["predicted"]
            if p_energy is not None and p_energy > _max_grid:
                ts_clean = ts_data['timestamp'].replace('-','').replace(':','').replace('T','').replace('Z','')
                active_alerts.append({
                    "alert_id": f"alt_{ts_clean}",
                    "timestamp": ts_data['timestamp'],
                    "type": "PEAK_GRID_DRAW",
                    "severity": "CRITICAL",
                    "threshold_value": _max_grid,
                    "triggered_value": p_energy,
                    "message": f"Forecast peak grid draw exceeded the {_max_grid} kWh maximum threshold."
                })
            p_carbon = ts_data["carbon_emissions"]["predicted"]
            if p_carbon is not None and p_carbon > _max_carbon:
                ts_clean = ts_data['timestamp'].replace('-','').replace(':','').replace('T','').replace('Z','')
                active_alerts.append({
                    "alert_id": f"alt_co2_{ts_clean}",
                    "timestamp": ts_data['timestamp'],
                    "type": "HIGH_CARBON_EMISSIONS",
                    "severity": "CRITICAL",
                    "threshold_value": _max_carbon,
                    "triggered_value": p_carbon,
                    "message": f"Forecast carbon emissions exceeded the {_max_carbon} kgCO2 threshold."
                })
                
        schema_output = {
            "metadata": {
                "device_or_site_id": device_id,
                "timezone": timezone,
                "range_start": range_start,
                "range_end": range_end,
                "latest_actual": last_ts_str,
                "units": {
                    "energy_draw": "kWh",
                    "carbon_emissions": "kgCO2"
                }
            },
            "timeseries": timeseries,
            "active_alerts": active_alerts
        }
        
        return schema_output
