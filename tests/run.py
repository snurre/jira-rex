"""Runs every test file in this folder. Run: uv run --no-project python tests/run.py"""

import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support

files = sorted(Path(__file__).parent.glob("test_*.py"))
total = sum(support.run(vars(importlib.import_module(path.stem)), summary=False) for path in files)
print(f"{total} passed")
