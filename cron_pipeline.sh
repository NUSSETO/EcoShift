#!/bin/bash
# EcoShift Data Ingestion Cron Wrapper
# This script sets up the environment and runs the data ingestion Python script.

# Navigate to the project directory
PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR/backend" || exit 1

# Prefer backend virtualenv if present
PYTHON_BIN="python3"
if [ -x "$PROJECT_DIR/backend/.venv/bin/python" ]; then
    PYTHON_BIN="$PROJECT_DIR/backend/.venv/bin/python"
fi

# Run the ingestion script
echo "Starting EcoShift Data Ingestion at $(date)"
"$PYTHON_BIN" data/data_ingest.py
EXIT_CODE=$?

if [ $EXIT_CODE -eq 0 ]; then
    echo "Data ingestion completed successfully."
else
    echo "Data ingestion failed with exit code $EXIT_CODE."
fi

exit $EXIT_CODE

# Example crontab entry to run this every day at 1 AM:
# 0 1 * * * /path/to/EcoShift/cron_pipeline.sh >> /tmp/ecoshift_cron.log 2>&1
