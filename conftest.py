"""Pytest bootstrap: put the project root on sys.path so `import src.*` works
when running `pytest` from the project root with no install step."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
