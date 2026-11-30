"""Logging setup for the care advisor.

Every request, guardrail decision, revision and error is written to
logs/pawpal_advisor.log so a run can be reviewed afterwards. The log stays on
the local machine and is not committed.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

LOGGER_NAME = "pawpal_advisor"
DEFAULT_LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "pawpal_advisor.log"
LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(message)s"

# Setting this environment variable sends the log somewhere else, which the tests use.
LOG_PATH_VARIABLE = "PAWPAL_LOG_FILE"


def get_logger() -> logging.Logger:
    """Return the advisor's logger.

    Until configure_file_logging() is called it only has a do-nothing handler,
    so importing the advisor in tests never writes a file.
    """
    logger = logging.getLogger(LOGGER_NAME)
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    return logger


def configure_file_logging(log_path: str | Path | None = None) -> logging.Logger:
    """Send the advisor's log records to a file, creating the folder if needed.

    With no path given, the PAWPAL_LOG_FILE environment variable is used if it
    is set, and logs/pawpal_advisor.log otherwise.
    """
    if log_path is None:
        log_path = os.environ.get(LOG_PATH_VARIABLE, DEFAULT_LOG_PATH)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    # The advisor's records should not also be printed by the root logger.
    logger.propagate = False

    resolved_path = Path(log_path).resolve()
    already_attached = any(
        isinstance(handler, logging.FileHandler) and Path(handler.baseFilename) == resolved_path
        for handler in logger.handlers
    )
    if already_attached:
        return logger

    try:
        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(resolved_path, encoding="utf-8")
    except OSError:
        # A read-only folder must not stop the advisor from answering.
        logger.addHandler(logging.NullHandler())
        return logger

    file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logger.addHandler(file_handler)
    return logger
