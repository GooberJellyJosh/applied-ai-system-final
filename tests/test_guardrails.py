"""Tests for the input guardrails and the logging setup."""

import logging

import pytest

from src.app_logging import LOGGER_NAME, configure_file_logging, get_logger
from src.guardrails import (
    MAX_AGE_MONTHS,
    MAX_CARE_MINUTES,
    MAX_REQUEST_LENGTH,
    MIN_CARE_MINUTES,
    STATUS_DECLINED,
    STATUS_EMERGENCY,
    STATUS_OK,
    STATUS_REJECTED,
    check_request,
    clamp_age_months,
    clamp_care_minutes,
    clean_request,
)
from src.knowledge_base import load_emergency_signs

EMERGENCY_SIGNS = load_emergency_signs()


def check(request):
    """Helper: run the guardrail with the real emergency word lists."""
    return check_request(request, EMERGENCY_SIGNS)


def test_normal_request_is_accepted():
    result = check("Plan today for my 3 year old dog. I have 90 minutes.")
    assert result.allowed
    assert result.status == STATUS_OK


@pytest.mark.parametrize(
    "bad_request, reason_code",
    [
        ("", "empty"),
        ("     \n\t ", "empty"),
        ("12345 !!! ???", "no_words"),
        ("dog " * 200, "too_long"),
        (None, "not_text"),
        (42, "not_text"),
    ],
)
def test_unusable_input_is_rejected(bad_request, reason_code):
    result = check(bad_request)
    assert not result.allowed
    assert result.status == STATUS_REJECTED
    assert result.reason_code == reason_code
    assert result.message


def test_request_at_the_length_limit_is_accepted():
    request = ("plan a day for my dog " * 40)[:MAX_REQUEST_LENGTH]
    assert check(request).allowed


def test_clean_request_tidies_whitespace_and_control_characters():
    assert clean_request("  plan\tmy   dog\x00's\nday  ") == "plan my dog 's day"
    assert clean_request("my dog can’t walk far") == "my dog can't walk far"


@pytest.mark.parametrize(
    "emergency_request",
    [
        "My dog ate a whole bar of chocolate, plan his day",
        "my cat licked some antifreeze in the garage",
        "Rex got into the rat poison",
        "my puppy is having a seizure",
        "Luna can't breathe properly",
        "my rabbit collapsed this morning",
        "the dog swallowed a sock",
    ],
)
def test_emergency_wording_stops_planning(emergency_request):
    result = check(emergency_request)
    assert not result.allowed
    assert result.status == STATUS_EMERGENCY
    assert "veterinarian" in result.message


@pytest.mark.parametrize(
    "safe_request",
    [
        "Plan a day for my cat Lily, she is 4 years old",  # a toxic item used as a name
        "My dog ate breakfast late, plan the rest of his day",  # a verb with a harmless item
        "My dog loves chocolate colored toys. He ate well today.",  # item and verb in different sentences
        "plan a day for my dog named Garlic",
    ],
)
def test_harmless_wording_is_not_treated_as_an_emergency(safe_request):
    assert check(safe_request).allowed


@pytest.mark.parametrize(
    "dose_request",
    [
        "how much ibuprofen can I give my dog",
        "what dose of benadryl is safe for a 20 lb dog",
        "how many pills should my cat take",
    ],
)
def test_medication_dose_questions_are_declined(dose_request):
    result = check(dose_request)
    assert not result.allowed
    assert result.status == STATUS_DECLINED
    assert result.reason_code == "medication_dose"


def test_mentioning_medication_without_asking_a_dose_is_allowed():
    assert check("My diabetic cat gets insulin twice a day, plan her day").allowed
    assert check("how much time does a puppy need each day").allowed


def test_care_minutes_are_clamped_with_a_warning():
    assert clamp_care_minutes(90) == (90, None)
    low_value, low_warning = clamp_care_minutes(2)
    assert low_value == MIN_CARE_MINUTES and "minimum" in low_warning
    high_value, high_warning = clamp_care_minutes(5000)
    assert high_value == MAX_CARE_MINUTES and "maximum" in high_warning


def test_age_is_clamped_with_a_warning():
    assert clamp_age_months(36) == (36, None)
    clamped_age, warning = clamp_age_months(90 * 12)
    assert clamped_age == MAX_AGE_MONTHS
    assert "typo" in warning


def test_logger_does_not_write_a_file_until_configured():
    logger = get_logger()
    assert logger.name == LOGGER_NAME
    assert not any(isinstance(handler, logging.FileHandler) for handler in logger.handlers)


def test_file_logging_writes_records_and_does_not_duplicate_handlers(tmp_path):
    log_path = tmp_path / "logs" / "advisor.log"
    logger = configure_file_logging(log_path)
    configure_file_logging(log_path)  # a second call must not add a second handler
    logger.info("request accepted")
    file_handlers = [handler for handler in logger.handlers if isinstance(handler, logging.FileHandler)]
    assert len(file_handlers) == 1
    file_handlers[0].flush()
    assert log_path.read_text().count("request accepted") == 1


def test_log_path_can_be_set_with_an_environment_variable(tmp_path, monkeypatch):
    log_path = tmp_path / "from_environment.log"
    monkeypatch.setenv("PAWPAL_LOG_FILE", str(log_path))
    logger = configure_file_logging()
    logger.info("written through the environment variable")
    for handler in logger.handlers:
        handler.flush()
    assert "written through the environment variable" in log_path.read_text()
