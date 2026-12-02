"""Shared project directories across ETL, Analytics, ML, LLM and API."""
import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent
SQL_DIR = BACKEND_DIR / "sql"
ANALYTICS_DIR = BACKEND_DIR / "app" / "analytics"
ML_DIR = BACKEND_DIR / "app" / "ml"

DATA_DIR = Path(os.getenv("ILFA_DATA_DIR", str(PROJECT_DIR / "data")))
LOG_DIR = Path(os.getenv("ILFA_LOG_DIR", str(PROJECT_DIR / "logs")))
ARTIFACTS_DIR = Path(os.getenv("ILFA_ARTIFACTS_DIR", str(PROJECT_DIR / "artifacts")))

ML_ARTIFACTS_DIR = Path(os.getenv("ML_ARTIFACTS_DIR", str(ARTIFACTS_DIR / "ml")))
