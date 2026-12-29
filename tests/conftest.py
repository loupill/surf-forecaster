import sys
from pathlib import Path

# Mirror the Airflow PYTHONPATH (/opt/airflow/src) so `from ingest.db import ...` resolves
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
