"""Pytest configuration for the wallet engine test suite."""

from __future__ import annotations

import sys
from pathlib import Path

# Make the engine package importable regardless of the working directory.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
