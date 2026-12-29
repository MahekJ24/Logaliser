"""Logaliser runs from the checkout or its equivalent container layout."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
__version__ = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"][
    "version"
]
