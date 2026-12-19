import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APP_ROLE", "web")
os.environ.setdefault("ENV_FILE", str(ROOT / ".env"))
