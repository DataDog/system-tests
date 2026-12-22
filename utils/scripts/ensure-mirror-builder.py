#!/usr/bin/env python3
"""Thin wrapper: run utils/_context/_mirror_builder.py directly."""

import os
import sys
from pathlib import Path

_REAL = Path(__file__).resolve().parents[1] / "_context" / "_mirror_builder.py"
os.execv(sys.executable, [sys.executable, str(_REAL), *sys.argv[1:]])  # noqa: S606
