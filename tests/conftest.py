"""Shared fixtures for the care advisor tests."""

from datetime import date
from pathlib import Path

import pytest

from src.knowledge_base import load_knowledge_base

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_HOUSEHOLD_PATH = PROJECT_ROOT / "data" / "sample_household.json"

# A fixed day so that no test depends on the date it happens to run on.
PLAN_DAY = date(2026, 12, 1)


@pytest.fixture(scope="session")
def knowledge_base():
    """The full knowledge base, including the sample household."""
    return load_knowledge_base(household_path=SAMPLE_HOUSEHOLD_PATH)


@pytest.fixture(scope="session")
def guides_only_knowledge_base():
    """The care guides with no saved household."""
    return load_knowledge_base()
