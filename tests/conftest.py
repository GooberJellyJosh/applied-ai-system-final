"""Shared fixtures for the care advisor tests."""

from datetime import date
from pathlib import Path

import logging

import pytest

from src.app_logging import LOG_PATH_VARIABLE, LOGGER_NAME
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


@pytest.fixture(autouse=True)
def isolated_advisor_log(tmp_path, monkeypatch):
    """Keep every test's log out of the project folder and off the shared logger afterwards."""
    monkeypatch.setenv(LOG_PATH_VARIABLE, str(tmp_path / "pawpal_advisor.log"))
    yield
    advisor_logger = logging.getLogger(LOGGER_NAME)
    for handler in list(advisor_logger.handlers):
        if isinstance(handler, logging.FileHandler):
            handler.close()
            advisor_logger.removeHandler(handler)
