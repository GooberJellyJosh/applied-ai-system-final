"""Smoke tests for the web app. Skipped when streamlit is not installed."""

import json

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402 - must come after the importorskip

from tests.conftest import PROJECT_ROOT, SAMPLE_HOUSEHOLD_PATH  # noqa: E402

APP_PATH = str(PROJECT_ROOT / "app.py")


@pytest.fixture
def household_file(tmp_path, monkeypatch):
    """Point the app at a temporary copy of the sample household."""
    household_copy = tmp_path / "data.json"
    household_copy.write_text(SAMPLE_HOUSEHOLD_PATH.read_text())
    monkeypatch.setenv("PAWPAL_DATA_FILE", str(household_copy))
    return household_copy


def submit_request(app, request_text):
    """Helper: type a request into the advisor form and press the button."""
    request_box = next(box for box in app.text_input if box.label == "Request")
    request_box.set_value(request_text)
    plan_button = next(button for button in app.button if button.label == "Plan the day")
    plan_button.click()
    return app.run()


def test_app_starts_without_errors(household_file):
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    assert not app.exception
    assert any("Ask the care advisor" in subheader.value for subheader in app.subheader)


def test_advisor_plan_is_shown_and_not_saved_until_approved(household_file):
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    app = submit_request(app, "Plan Mochi's day")
    assert not app.exception
    assert any(metric.label == "Status" and metric.value == "planned" for metric in app.metric)
    # Showing a plan must not change the saved household.
    assert household_file.read_text() == SAMPLE_HOUSEHOLD_PATH.read_text()

    add_button = next(button for button in app.button if button.label.startswith("Add these"))
    app = add_button.click().run()
    assert not app.exception
    mochi = next(pet for pet in json.loads(household_file.read_text())["pets"] if pet["name"] == "Mochi")
    assert len(mochi["tasks"]) == 7


def test_emergency_request_shows_a_message_and_no_plan(household_file):
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    app = submit_request(app, "my dog ate chocolate")
    assert not app.exception
    assert any("veterinarian" in error.value for error in app.error)
    assert not any(button.label.startswith("Add these") for button in app.button)
