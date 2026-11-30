"""Tests for the self-checks and the confidence score."""

from src import plan_checker
from src.care_planner import build_care_plan_spec
from src.plan_checker import run_checks, score_confidence
from src.request_parser import parse_request
from src.retriever import Retriever
from src.scheduler_tools import SchedulerToolbox
from tests.conftest import PLAN_DAY


def draft(request, knowledge_base):
    """Helper: build a toolbox with every care need placed at its preferred time."""
    parsed = parse_request(request, PLAN_DAY, knowledge_base.household_owner)
    hits = Retriever(knowledge_base.documents).search(parsed.retrieval_query)
    spec = build_care_plan_spec(parsed, hits, knowledge_base)
    toolbox = SchedulerToolbox(spec, knowledge_base.household_owner)
    for need in spec.needs:
        for occurrence_index in range(need.times_per_day):
            toolbox.add_task(need, occurrence_index)
    return parsed, spec, toolbox


def task_named(toolbox, description):
    """Helper: the first active task with this description."""
    return next(planned for planned in toolbox.active_tasks() if planned.task.description == description)


def test_clean_draft_passes_every_required_check(guides_only_knowledge_base):
    _, spec, toolbox = draft("plan for my 3 year old dog, I have 3 hours", guides_only_knowledge_base)
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.all_required_passed
    assert report.required_total == 9
    assert report.summary() == "9/9 checks passed"
    assert report.advisory_notes == []


def test_overlap_fails_the_conflict_check(guides_only_knowledge_base):
    _, spec, toolbox = draft("plan for my 3 year old dog, I have 3 hours", guides_only_knowledge_base)
    toolbox.move_task(task_named(toolbox, "Breakfast"), "07:10", "test")  # inside the 07:00-07:30 walk
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.failed(plan_checker.NO_TIME_CONFLICTS)
    assert "Morning walk" in report.result(plan_checker.NO_TIME_CONFLICTS).detail


def test_task_inside_blocked_hours_fails(guides_only_knowledge_base):
    _, spec, toolbox = draft("my 3 year old dog on a very hot day, 3 hours", guides_only_knowledge_base)
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    # The evening walk is drafted at 17:00, inside the 10:00-18:00 outdoor window.
    assert report.failed(plan_checker.OUTSIDE_BLOCKED_HOURS)
    assert "Evening walk" in report.result(plan_checker.OUTSIDE_BLOCKED_HOURS).detail


def test_window_only_applies_to_tasks_with_its_tag(guides_only_knowledge_base):
    _, spec, toolbox = draft("my 3 year old dog on a very hot day, 3 hours", guides_only_knowledge_base)
    violating_names = {planned.task.description for planned, _ in plan_checker.blocked_window_violations(spec, toolbox)}
    # Water top-ups happen indoors at 11:00 and 15:00 and are not outdoor tasks.
    assert "Cool water top-up" not in violating_names


def test_high_priority_task_that_does_not_fit_fails(guides_only_knowledge_base):
    _, spec, toolbox = draft("plan for my 3 year old dog, I have 30 minutes", guides_only_knowledge_base)
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.failed(plan_checker.ESSENTIAL_CARE_FITS)
    assert report.failed(plan_checker.EVERYTHING_FITS_CARE_TIME)


def test_only_optional_care_left_out_is_a_note_not_a_failure(guides_only_knowledge_base):
    # 85 minutes fits the 80 minutes of high-priority care but not the optional tasks.
    _, spec, toolbox = draft("plan for my 3 year old dog, I have 85 minutes", guides_only_knowledge_base)
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.all_required_passed
    assert [note.name for note in report.advisory_notes] == [plan_checker.EVERYTHING_FITS_CARE_TIME]


def test_dropped_high_priority_task_fails_essential_care(guides_only_knowledge_base):
    _, spec, toolbox = draft("plan for my 3 year old dog, I have 3 hours", guides_only_knowledge_base)
    toolbox.drop_task(task_named(toolbox, "Dinner"), "test")
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.failed(plan_checker.ESSENTIAL_CARE_FITS)


def test_session_longer_than_the_guide_limit_fails(guides_only_knowledge_base):
    _, spec, toolbox = draft("my 3 year old dog has arthritis, 3 hours", guides_only_knowledge_base)
    task_named(toolbox, "Morning walk").task.duration_minutes = 40
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.failed(plan_checker.SESSION_LIMITS_RESPECTED)
    assert "limit 15" in report.result(plan_checker.SESSION_LIMITS_RESPECTED).detail


def test_missing_potty_break_fails_the_spacing_check(guides_only_knowledge_base):
    _, spec, toolbox = draft("plan for my puppy, I have 4 hours", guides_only_knowledge_base)
    midday_break = next(planned for planned in toolbox.active_tasks() if planned.task.time == "13:00")
    toolbox.drop_task(midday_break, "test")
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.failed(plan_checker.CARE_SPACING_OK)
    assert "6h 00m" in report.result(plan_checker.CARE_SPACING_OK).detail


def test_task_without_a_known_source_fails(guides_only_knowledge_base):
    _, spec, toolbox = draft("plan for my 3 year old dog, I have 3 hours", guides_only_knowledge_base)
    task_named(toolbox, "Brush coat").source_id = "made:up"
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.failed(plan_checker.EVERY_TASK_CITES_A_GUIDE)


def test_task_outside_day_hours_fails(guides_only_knowledge_base):
    _, spec, toolbox = draft("plan for my 3 year old dog, I have 3 hours", guides_only_knowledge_base)
    toolbox.move_task(task_named(toolbox, "Brush coat"), "23:30", "test")
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.failed(plan_checker.INSIDE_DAY_HOURS)


def test_changing_a_saved_task_fails(knowledge_base):
    _, spec, toolbox = draft("plan Mochi's day", knowledge_base)
    saved_walk = next(planned for planned in toolbox.planned_tasks if planned.is_saved)
    saved_walk.task.time = "06:45"
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert report.failed(plan_checker.SAVED_TASKS_UNCHANGED)


def test_clash_between_two_saved_tasks_is_a_note_not_a_failure(knowledge_base):
    _, spec, toolbox = draft("plan Mochi's day", knowledge_base)
    saved = {planned.task.description: planned for planned in toolbox.planned_tasks if planned.is_saved}
    # Make two saved tasks overlap, as if the owner had saved them that way.
    saved["Thyroid pill"].task.time = saved["Thyroid pill"].preferred_time = "07:45"
    for planned in list(toolbox.active_tasks()):
        if not planned.is_saved:
            toolbox.drop_task(planned, "test")  # leave only the saved tasks
    report = run_checks(spec, toolbox, toolbox.build_daily_plan())
    assert not report.failed(plan_checker.NO_TIME_CONFLICTS)
    assert "Thyroid pill" in report.result(plan_checker.SAVED_SCHEDULE_IS_CLEAN).detail


def test_confidence_is_high_for_a_clear_request_that_fits(guides_only_knowledge_base):
    parsed, spec, toolbox = draft("plan for my 3 year old dog, I have 3 hours", guides_only_knowledge_base)
    daily_plan = toolbox.build_daily_plan()
    confidence = score_confidence(parsed, spec, run_checks(spec, toolbox, daily_plan), toolbox, daily_plan, 0)
    assert confidence.level == "high"
    assert confidence.parts["care_coverage"] == 1.0
    assert confidence.caps_applied == []


def test_confidence_is_capped_when_a_check_fails(guides_only_knowledge_base):
    parsed, spec, toolbox = draft("plan for my 3 year old dog, I have 30 minutes", guides_only_knowledge_base)
    daily_plan = toolbox.build_daily_plan()
    confidence = score_confidence(parsed, spec, run_checks(spec, toolbox, daily_plan), toolbox, daily_plan, 0)
    assert confidence.value <= plan_checker.CAP_WHEN_A_CHECK_FAILED
    assert confidence.level == "low"
    assert "a check failed" in confidence.caps_applied


def test_confidence_is_capped_when_the_age_was_assumed(guides_only_knowledge_base):
    parsed, spec, toolbox = draft("plan for my dog, I have 3 hours", guides_only_knowledge_base)
    daily_plan = toolbox.build_daily_plan()
    confidence = score_confidence(parsed, spec, run_checks(spec, toolbox, daily_plan), toolbox, daily_plan, 0)
    assert confidence.value <= plan_checker.CAP_WHEN_AGE_WAS_ASSUMED
    assert confidence.level == "medium"


def test_assumed_age_does_not_matter_when_the_guide_covers_every_life_stage(guides_only_knowledge_base):
    # There is one rabbit guide for all ages, so a missing age changes nothing.
    parsed, spec, toolbox = draft("plan for my bunny, I have 3 hours", guides_only_knowledge_base)
    daily_plan = toolbox.build_daily_plan()
    confidence = score_confidence(parsed, spec, run_checks(spec, toolbox, daily_plan), toolbox, daily_plan, 0)
    assert parsed.life_stage_was_assumed and not spec.age_was_assumed
    assert confidence.level == "high"


def test_confidence_is_capped_when_several_pets_were_named(guides_only_knowledge_base):
    parsed, spec, toolbox = draft("plan for my 3 year old dog and my cat, 3 hours", guides_only_knowledge_base)
    daily_plan = toolbox.build_daily_plan()
    confidence = score_confidence(parsed, spec, run_checks(spec, toolbox, daily_plan), toolbox, daily_plan, 0)
    assert confidence.value <= plan_checker.CAP_WHEN_SEVERAL_PETS


def test_each_revision_lowers_confidence_a_little(guides_only_knowledge_base):
    parsed, spec, toolbox = draft("plan for my 3 year old dog, I have 3 hours", guides_only_knowledge_base)
    daily_plan = toolbox.build_daily_plan()
    report = run_checks(spec, toolbox, daily_plan)
    no_revisions = score_confidence(parsed, spec, report, toolbox, daily_plan, 0).value
    two_revisions = score_confidence(parsed, spec, report, toolbox, daily_plan, 2).value
    many_revisions = score_confidence(parsed, spec, report, toolbox, daily_plan, 10).value
    assert two_revisions == round(no_revisions - 0.06, 2)
    assert many_revisions == round(no_revisions - plan_checker.MAX_REVISION_PENALTY, 2)


def test_care_coverage_counts_left_out_tasks_by_priority(guides_only_knowledge_base):
    _, _, toolbox = draft("plan for my 3 year old dog, I have 85 minutes", guides_only_knowledge_base)
    coverage = plan_checker.care_coverage(toolbox, toolbox.build_daily_plan())
    assert 0.5 < coverage < 1.0
