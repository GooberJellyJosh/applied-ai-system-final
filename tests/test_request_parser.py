"""Tests for reading a plain-English request."""

from datetime import timedelta

import pytest

from src.request_parser import (
    ADULT,
    SENIOR,
    YOUNG,
    find_age_months,
    find_away_window,
    find_care_minutes,
    find_new_pet_name,
    life_stage_for_age,
    parse_request,
)
from tests.conftest import PLAN_DAY


def parse(request, knowledge_base=None):
    """Helper: parse a request on the fixed test day."""
    household_owner = knowledge_base.household_owner if knowledge_base else None
    return parse_request(request, PLAN_DAY, household_owner)


def test_full_request_is_understood():
    parsed = parse("Plan tomorrow for Biscuit, my 4 month old puppy. I have 90 minutes.")
    assert parsed.pet_name == "Biscuit"
    assert parsed.species == "dog"
    assert parsed.life_stage == YOUNG
    assert parsed.age_months == 4
    assert parsed.care_minutes == 90
    assert parsed.plan_date == PLAN_DAY + timedelta(days=1)
    assert parsed.evidence["age"] == 'you said "4 month old"'


@pytest.mark.parametrize(
    "wording, expected_species",
    [
        ("my golden retriever", "dog"),
        ("our kitty", "cat"),
        ("a maine coon", "cat"),
        ("two bunnies", "rabbit"),
        ("the german shepherd next door", "dog"),
    ],
)
def test_species_is_found_from_synonyms_and_breeds(wording, expected_species):
    assert parse(f"plan a day for {wording}").species == expected_species


def test_species_word_inside_another_word_is_ignored():
    # "cat" is inside "catch" and "dog" is inside "dogma".
    parsed = parse("help me catch up on dogma")
    assert parsed.species is None


@pytest.mark.parametrize(
    "wording, expected_months",
    [
        ("4 month old", 4),
        ("four-month-old", 4),
        ("3 years old", 36),
        ("a year old", 12),
        ("8 week old", 2),
        ("is 6 months", 6),
        ("7 yo", 84),
        ("aged 10", 120),
    ],
)
def test_age_wordings(wording, expected_months):
    months, _ = find_age_months(f"my dog {wording}")
    assert months == expected_months


def test_number_inside_a_word_is_not_read_as_an_age():
    # "kitten" ends in "ten", which must not become "ten month old".
    assert find_age_months("my kitten month old sister") is None


@pytest.mark.parametrize(
    "species, age_months, expected_stage",
    [
        ("dog", 11, YOUNG),
        ("dog", 12, ADULT),
        ("dog", 96, SENIOR),
        ("cat", 131, ADULT),
        ("cat", 132, SENIOR),
        ("rabbit", 5, YOUNG),
        ("rabbit", 72, SENIOR),
    ],
)
def test_life_stage_boundaries(species, age_months, expected_stage):
    assert life_stage_for_age(species, age_months) == expected_stage


def test_life_stage_word_is_used_when_no_age_is_given():
    assert parse("my elderly cat").life_stage == SENIOR
    assert parse("our new kitten").life_stage == YOUNG
    # "old" inside "4 month old" must not mean senior.
    assert parse("my 4 month old dog").life_stage == YOUNG


def test_missing_age_assumes_adult_and_says_so():
    parsed = parse("plan a day for my dog")
    assert parsed.life_stage == ADULT
    assert parsed.life_stage_was_assumed
    assert "assumed an adult" in parsed.evidence["age"]


@pytest.mark.parametrize(
    "wording, expected_minutes",
    [
        ("i have 90 minutes", 90),
        ("45 min free", 45),
        ("2 hours today", 120),
        ("1.5 hrs", 90),
        ("an hour and a half", 90),
        ("half an hour", 30),
        ("1 hour and 30 minutes", 90),
    ],
)
def test_care_time_wordings(wording, expected_minutes):
    minutes, _ = find_care_minutes(wording)
    assert minutes == expected_minutes


def test_task_length_is_not_read_as_the_time_budget():
    assert find_care_minutes("give my dog a 30 minute walk") is None
    assert parse("my 4 month old puppy").care_minutes is None


def test_care_time_outside_the_limits_is_clamped_with_a_warning():
    parsed = parse("my dog, I have 3 minutes")
    assert parsed.care_minutes == 15
    assert any("minimum" in warning for warning in parsed.warnings)


def test_impossible_age_is_clamped_with_a_warning():
    parsed = parse("my 90 year old dog")
    assert parsed.life_stage == SENIOR
    assert any("typo" in warning for warning in parsed.warnings)


@pytest.mark.parametrize(
    "wording, expected_window",
    [
        ("i work 9 to 5", ("09:00", "17:00")),
        ("at the office from 8am to 4pm", ("08:00", "16:00")),
        ("away 10-2", ("10:00", "14:00")),
        ("my shift is 8:30 until 17:00", ("08:30", "17:00")),
    ],
)
def test_away_window_wordings(wording, expected_window):
    window, _ = find_away_window(wording)
    assert window == expected_window


def test_number_range_without_away_wording_is_ignored():
    assert find_away_window("give him 2 to 3 walks") is None


@pytest.mark.parametrize(
    "request_text, expected_name",
    [
        ("Plan a day for Biscuit", "Biscuit"),
        ("my dog Rex needs a plan", "Rex"),
        ("Rex is my dog", "Rex"),
        ("a kitten named Pixel", "Pixel"),
        ("Plan my dog's day", None),
        ("Today is a hot day for my dog", None),
    ],
)
def test_new_pet_name_wordings(request_text, expected_name):
    assert find_new_pet_name(request_text) == expected_name


def test_saved_pet_supplies_species_and_age(knowledge_base):
    parsed = parse("what does luna need today?", knowledge_base)
    assert parsed.saved_pet.name == "Luna"
    assert parsed.species == "cat"
    assert parsed.age_months == 144
    assert parsed.life_stage == SENIOR
    assert "saved pets" in parsed.evidence["pet"]


def test_two_saved_pets_plans_the_first_and_warns(knowledge_base):
    parsed = parse("plan for Mochi and Luna", knowledge_base)
    assert parsed.pet_name == "Mochi"
    assert any("Luna" in warning for warning in parsed.warnings)


def test_two_species_plans_the_first_and_warns():
    parsed = parse("plan for my dog and my cat")
    assert parsed.species == "dog"
    assert any("cat" in warning for warning in parsed.warnings)


def test_unsupported_species_is_reported():
    parsed = parse("my hamster needs a routine")
    assert parsed.species is None
    assert parsed.unsupported_species == "hamster"


def test_search_text_drops_negated_words_and_adds_the_life_stage():
    parsed = parse("my puppy is not overweight")
    assert "overweight" not in parsed.retrieval_query
    assert parsed.retrieval_query.endswith("dog puppy")


def test_day_defaults_to_today():
    parsed = parse("plan for my cat")
    assert parsed.plan_date == PLAN_DAY
    assert "assumed today" in parsed.evidence["day"]
