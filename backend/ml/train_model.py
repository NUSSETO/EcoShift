"""
XGBoost model training pipeline for EcoShift energy and carbon forecasting.

Reads historical_data.parquet, engineers 17 features (temporal + lag + rolling),
trains a MultiOutputRegressor(XGBRegressor) to predict both energy_draw and
carbon_emissions simultaneously, and saves the artifact as forecaster.pkl.

Features (17):
    Temporal: hour, dayofweek, month
    Lag:      1h, 6h, 24h, 48h  (x2 metrics = 8)
    Rolling:  6h, 12h, 24h mean  (x2 metrics = 6)
"""

import os
import sys
import json
import logging
import tempfile
from datetime import datetime, timezone
import pandas as pd
import numpy as np
from pathlib import Path
from sklearn.model_selection import train_test_split
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.multioutput import MultiOutputRegressor
from xgboost import XGBRegressor
import joblib

# Set up logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
logger = logging.getLogger(__name__)

def main():
    base_dir = Path(__file__).parent
    data_file = base_dir.parent / "data" / "historical_data.parquet"

    logger.info(f"Loading data from {data_file}...")
    if not data_file.exists():
        logger.error(f"Data file not found at {data_file}. Please run data ingest first.")
        sys.exit(1)
        
    df = pd.read_parquet(data_file)

    df = df.reset_index()
    time_col = 'timestamp' if 'timestamp' in df.columns else df.columns[0]
    df['datetime'] = pd.to_datetime(df[time_col], utc=True, errors='coerce')
    df = df.dropna(subset=['datetime']).sort_values('datetime').drop_duplicates(subset=['datetime'], keep='last')

    # Reindex to a regular 1-hour UTC grid before shifting so lag/rolling
    # features reflect exact elapsed hours rather than row counts across gaps.
    df = df.set_index('datetime').asfreq('1h').reset_index()

    df['energy_draw']     = df['energy_draw_kwh']
    df['carbon_emissions'] = df['carbon_emissions_kg']

    # ── Time features ──────────────────────────────────────────────────────
    df['hour']       = df['datetime'].dt.hour
    df['dayofweek']  = df['datetime'].dt.dayofweek
    df['month']      = df['datetime'].dt.month

    # ── Lag features (shifted so we only use past values) ──────────────────
    # 24h lag — same hour yesterday (primary predictor)
    df['lag_24_energy'] = df['energy_draw'].shift(24)
    df['lag_24_carbon'] = df['carbon_emissions'].shift(24)
    # 48h lag — same hour 2 days ago (captures weekly/multi-day patterns)
    df['lag_48_energy'] = df['energy_draw'].shift(48)
    df['lag_48_carbon'] = df['carbon_emissions'].shift(48)
    # 1h lag — immediate prior value (captures short-term momentum)
    df['lag_1_energy']  = df['energy_draw'].shift(1)
    df['lag_1_carbon']  = df['carbon_emissions'].shift(1)
    # 6h lag — intraday context
    df['lag_6_energy']  = df['energy_draw'].shift(6)
    df['lag_6_carbon']  = df['carbon_emissions'].shift(6)

    # ── Rolling mean features (built on lagged values to avoid leakage) ────
    df['rolling_24_energy'] = df['lag_24_energy'].rolling(window=24).mean()
    df['rolling_24_carbon'] = df['lag_24_carbon'].rolling(window=24).mean()
    df['rolling_6_energy']  = df['lag_1_energy'].rolling(window=6).mean()
    df['rolling_6_carbon']  = df['lag_1_carbon'].rolling(window=6).mean()
    df['rolling_12_energy'] = df['lag_1_energy'].rolling(window=12).mean()
    df['rolling_12_carbon'] = df['lag_1_carbon'].rolling(window=12).mean()

    df_clean = df.dropna().copy()
    if len(df_clean) < 10:
        logger.error(f"Insufficient training rows after lag feature engineering ({len(df_clean)} rows).")
        sys.exit(1)

    features = [
        'hour', 'dayofweek', 'month',
        'lag_1_energy',  'lag_1_carbon',
        'lag_6_energy',  'lag_6_carbon',
        'lag_24_energy', 'lag_24_carbon',
        'lag_48_energy', 'lag_48_carbon',
        'rolling_6_energy',  'rolling_6_carbon',
        'rolling_12_energy', 'rolling_12_carbon',
        'rolling_24_energy', 'rolling_24_carbon',
    ]
    targets = ['energy_draw', 'carbon_emissions']

    X = df_clean[features]
    y = df_clean[targets]

    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.1, shuffle=False)

    logger.info("Training XGBoost MultiOutput model with enriched features...")
    model = MultiOutputRegressor(
        XGBRegressor(
            n_estimators=300,
            max_depth=6,
            learning_rate=0.05,
            subsample=0.8,
            colsample_bytree=0.8,
            min_child_weight=3,
            random_state=42,
            n_jobs=-1,
        )
    )
    model.fit(X_train, y_train)

    y_pred = model.predict(X_test)

    mae_energy  = float(mean_absolute_error(y_test['energy_draw'],     y_pred[:, 0]))
    rmse_energy = float(np.sqrt(mean_squared_error(y_test['energy_draw'],  y_pred[:, 0])))
    r2_energy   = float(r2_score(y_test['energy_draw'], y_pred[:, 0]))
    
    mae_carbon  = float(mean_absolute_error(y_test['carbon_emissions'], y_pred[:, 1]))
    rmse_carbon = float(np.sqrt(mean_squared_error(y_test['carbon_emissions'], y_pred[:, 1])))
    r2_carbon   = float(r2_score(y_test['carbon_emissions'], y_pred[:, 1]))

    logger.info("Model Training Complete.")
    logger.info(f"Energy Draw      — MAE: {mae_energy:.2f} kWh,   RMSE: {rmse_energy:.2f} kWh,   R²: {r2_energy:.4f}")
    logger.info(f"Carbon Emissions — MAE: {mae_carbon:.2f} kgCO2, RMSE: {rmse_carbon:.2f} kgCO2, R²: {r2_carbon:.4f}")

    # Save metrics
    metrics = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "energy": {
            "mae": mae_energy,
            "rmse": rmse_energy,
            "r2": r2_energy
        },
        "carbon": {
            "mae": mae_carbon,
            "rmse": rmse_carbon,
            "r2": r2_carbon
        }
    }
    metrics_file = base_dir / 'model_metrics.json'
    fd, tmp_metrics = tempfile.mkstemp(dir=base_dir, suffix=".json.tmp")
    os.close(fd)
    try:
        with open(tmp_metrics, 'w') as f:
            json.dump(metrics, f, indent=2)
        os.chmod(tmp_metrics, 0o644)
        os.replace(tmp_metrics, metrics_file)
    except Exception:
        if os.path.exists(tmp_metrics):
            os.remove(tmp_metrics)
        raise
    logger.info(f"Saved model metrics to {metrics_file.name}")

    model_file = base_dir / 'forecaster.pkl'
    fd, tmp_model = tempfile.mkstemp(dir=base_dir, suffix=".pkl.tmp")
    os.close(fd)
    try:
        joblib.dump(model, tmp_model)
        os.chmod(tmp_model, 0o644)
        os.replace(tmp_model, model_file)
    except Exception:
        if os.path.exists(tmp_model):
            os.remove(tmp_model)
        raise
    logger.info(f"Saved model artifact to {model_file.name}")

if __name__ == "__main__":
    main()
