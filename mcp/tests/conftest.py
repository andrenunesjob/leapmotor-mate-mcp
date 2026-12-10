import runpy
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "mcp" / "src")]
upstream = runpy.run_path(str(ROOT / "tests" / "conftest.py"))


def pytest_sessionstart(session):
    upstream["pytest_sessionstart"](session)
