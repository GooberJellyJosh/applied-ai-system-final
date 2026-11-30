"""Tests for turning retrieved guides into a care plan specification."""

import pytest

from src.care_planner import ALL_TASKS, DEFAULT_CARE_MINUTES, REQUEST_SOURCE_ID, build_care_plan_spec, select_notes
from src.request_parser import parse_request
from src.retriever import Retriever
from tests.conftest import PLAN_DAY


def plan_spec_for(request, knowledge_base):
    """Helper: parse, retrieve, and build the plan specification for a request."""
    parsed = parse_request(request, PLAN_DAY, knowledge_base.household_owner)
    hits = Retriever(knowledge_base.documents).search(parsed.retrieval_query)
    return build_care_plan_spec(parsed, hits, knowledge_base)


def need_by_id(spec, need_id):
    """Helper: the care need with this id, or None."""
    return next((need for need in spec.needs if need.need_id == need_id), None)


def test_routine_guide_matches_species_and_life_stage(guides_only_knowledge_base):
    spec = plan_spec_for("plan a day for my 4 month old puppy", guides_only_knowledge_base)
    assert spec.sources[0].doc_id == "routine:dog-young"
    assert spec.life_stage_name == "puppy"
    assert need_by_id(spec, "potty").times_per_day == 6


def test_puppy_walk_length_grows_with_age(guides_only_knowledge_base):
    four_months = plan_spec_for("my 4 month old puppy", guides_only_knowledge_base)
    assert need_by_id(four_months, "walk").duration_minutes == 20
    # Eleven months would be 55 minutes by the rule, so the guide's 30 minute limit applies.
    eleven_months = plan_spec_for("my 11 month old puppy", guides_only_knowledge_base)
    assert need_by_id(eleven_months, "walk").duration_minutes == 30
    # Without an age the guide's default length is kept.
    unknown_age = plan_spec_for("my puppy", guides_only_knowledge_base)
    assert need_by_id(unknown_age, "walk").duration_minutes == 15


def test_arthritis_note_caps_exercise_and_adds_a_joint_check(guides_only_knowledge_base):
    spec = plan_spec_for("my 4 year old dog has arthritis", guides_only_knowledge_base)
    walk = need_by_id(spec, "walk")
    assert walk.duration_minutes == 15
    assert walk.max_duration_minutes == 15
    assert need_by_id(spec, "joint-care") is not None
    assert "health:arthritis" in spec.source_ids()
    assert any("cut from 30 to 15" in change for change in spec.changes)


def test_negated_condition_does_not_apply_its_note(guides_only_knowledge_base):
    spec = plan_spec_for("my dog does not have arthritis", guides_only_knowledge_base)
    assert "health:arthritis" not in spec.source_ids()
    assert need_by_id(spec, "walk").duration_minutes == 30


def test_post_surgery_removes_exercise_and_adds_checks(guides_only_knowledge_base):
    spec = plan_spec_for("my adult dog is recovering from surgery", guides_only_knowledge_base)
    assert need_by_id(spec, "walk") is None
    assert need_by_id(spec, "potty").times_per_day == 4
    assert need_by_id(spec, "incision-check").priority == "high"


def test_species_specific_addition_is_skipped_for_other_species(guides_only_knowledge_base):
    # Leash potty breaks are only added for dogs.
    spec = plan_spec_for("my cat is recovering from surgery", guides_only_knowledge_base)
    assert need_by_id(spec, "potty") is None
    assert need_by_id(spec, "incision-check") is not None


def test_note_does_not_duplicate_a_need_the_routine_already_has(guides_only_knowledge_base):
    # The puppy routine already has six potty breaks, so the surgery note's four are not added.
    spec = plan_spec_for("my puppy is recovering from surgery", guides_only_knowledge_base)
    potty_needs = [need for need in spec.needs if need.need_id == "potty"]
    assert len(potty_needs) == 1
    assert potty_needs[0].times_per_day == 6


def test_rest_wins_when_notes_disagree(guides_only_knowledge_base):
    # Overweight adds an activity session, but surgery recovery removes all exercise.
    spec = plan_spec_for("my overweight dog is recovering from surgery", guides_only_knowledge_base)
    assert need_by_id(spec, "extra-activity") is None


def test_diabetes_fixes_meal_times_and_adds_insulin(guides_only_knowledge_base):
    spec = plan_spec_for("my diabetic senior cat", guides_only_knowledge_base)
    meals = need_by_id(spec, "meal")
    assert meals.preferred_times == ["07:00", "19:00"]
    assert meals.fixed_time
    assert need_by_id(spec, "insulin").fixed_time
    assert any("never sets or changes a dose" in advice_text for advice_text, _ in spec.advice)


def test_hot_weather_blocks_outdoor_hours_and_caps_exercise(guides_only_knowledge_base):
    spec = plan_spec_for("it is very hot today, plan for my 3 year old dog", guides_only_knowledge_base)
    assert [(window.start, window.end, window.applies_to_tag) for window in spec.blocked_windows] == [
        ("10:00", "18:00", "outdoor")
    ]
    assert need_by_id(spec, "walk").duration_minutes == 20
    assert need_by_id(spec, "cool-water").times_per_day == 2


def test_note_for_another_species_is_not_applied(guides_only_knowledge_base):
    # The rainy day note is written for dogs only.
    spec = plan_spec_for("plan a rainy day for my rabbit", guides_only_knowledge_base)
    assert spec.source_ids() == ["routine:rabbit-any"]


def test_workday_note_uses_the_hours_from_the_request(guides_only_knowledge_base):
    spec = plan_spec_for("my cat, I work from 8am to 4pm", guides_only_knowledge_base)
    assert len(spec.blocked_windows) == 1
    window = spec.blocked_windows[0]
    assert (window.start, window.end, window.applies_to_tag) == ("08:00", "16:00", ALL_TASKS)
    assert window.source_id == "situation:workday"


def test_workday_note_falls_back_to_its_default_hours(guides_only_knowledge_base):
    spec = plan_spec_for("my cat, I am at the office all day", guides_only_knowledge_base)
    assert (spec.blocked_windows[0].start, spec.blocked_windows[0].end) == ("09:00", "17:00")


def test_away_hours_without_the_workday_note_still_block_the_day(guides_only_knowledge_base):
    # "out" is not one of the workday note's keywords, but the hours are still honored.
    spec = plan_spec_for("my cat, I am out 10 to 2", guides_only_knowledge_base)
    assert spec.blocked_windows[0].source_id == REQUEST_SOURCE_ID
    assert (spec.blocked_windows[0].start, spec.blocked_windows[0].end) == ("10:00", "14:00")


def test_care_time_comes_from_request_then_household_then_default(knowledge_base, guides_only_knowledge_base):
    stated = plan_spec_for("my dog, I have 45 minutes", knowledge_base)
    assert (stated.care_minutes, stated.care_minutes_was_assumed) == (45, False)
    from_household = plan_spec_for("plan for my dog", knowledge_base)
    assert (from_household.care_minutes, from_household.care_minutes_was_assumed) == (150, True)
    default = plan_spec_for("plan for my dog", guides_only_knowledge_base)
    assert (default.care_minutes, default.care_minutes_was_assumed) == (DEFAULT_CARE_MINUTES, True)


def test_saved_pet_profile_is_listed_as_a_source(knowledge_base):
    spec = plan_spec_for("plan Luna's day", knowledge_base)
    assert spec.pet_name == "Luna"
    assert spec.source_ids() == ["routine:cat-senior", "pet:luna"]


def test_unnamed_pet_gets_a_readable_name(guides_only_knowledge_base):
    assert plan_spec_for("plan for my rabbit", guides_only_knowledge_base).pet_name == "Your rabbit"


def test_no_species_means_no_plan(guides_only_knowledge_base):
    assert plan_spec_for("plan my day", guides_only_knowledge_base) is None


def test_planning_does_not_change_the_knowledge_base(guides_only_knowledge_base):
    plan_spec_for("my dog has arthritis", guides_only_knowledge_base)
    adult_dog_guide = guides_only_knowledge_base.get("routine:dog-adult")
    untouched_walk = next(need for need in adult_dog_guide.care_needs if need.need_id == "walk")
    assert untouched_walk.duration_minutes == 30
    assert untouched_walk.max_duration_minutes == 60


@pytest.mark.parametrize("request_text", ["my dog loves long walks", "feed my cat her dinner"])
def test_everyday_words_do_not_trigger_notes(request_text, guides_only_knowledge_base):
    parsed = parse_request(request_text, PLAN_DAY)
    hits = Retriever(guides_only_knowledge_base.documents).search(parsed.retrieval_query)
    assert select_notes(hits, parsed.species) == []
