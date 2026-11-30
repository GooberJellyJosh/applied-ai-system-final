"""Tests for the scheduler tools the advisor uses."""

from datetime import date, timedelta

import pytest

from src.care_planner import build_care_plan_spec
from src.knowledge_base import load_knowledge_base
from src.pawpal_system import Owner, Pet, Task
from src.request_parser import parse_request
from src.retriever import Retriever
from src.scheduler_tools import SAVED_SOURCE_ID, SchedulerToolbox, task_is_due_on, to_clock_time, to_minutes
from tests.conftest import PLAN_DAY


def toolbox_for(request, knowledge_base):
    """Helper: build the plan specification for a request and open a toolbox on it."""
    parsed = parse_request(request, PLAN_DAY, knowledge_base.household_owner)
    hits = Retriever(knowledge_base.documents).search(parsed.retrieval_query)
    spec = build_care_plan_spec(parsed, hits, knowledge_base)
    return SchedulerToolbox(spec, knowledge_base.household_owner)


def need_by_id(toolbox, need_id):
    """Helper: the care need with this id from the toolbox's plan specification."""
    return next(need for need in toolbox.spec.needs if need.need_id == need_id)


def test_clock_time_conversions_round_trip():
    assert to_minutes("07:30") == 450
    assert to_clock_time(450) == "07:30"
    assert to_clock_time(to_minutes("21:05")) == "21:05"


@pytest.mark.parametrize(
    "frequency, due_offset_days, completed, expected",
    [
        ("daily", -5, False, True),  # a daily task happens every day
        ("daily", 0, True, False),  # unless today's was already done
        ("weekly", -14, False, True),  # same weekday, two weeks later
        ("weekly", -3, False, False),  # a different weekday
        ("once", 0, False, True),
        ("once", -1, False, False),
        ("once", 0, True, False),
    ],
)
def test_which_saved_tasks_are_due_on_the_plan_day(frequency, due_offset_days, completed, expected):
    task = Task("Pill", "08:00", 5, "high", frequency, due_date=PLAN_DAY + timedelta(days=due_offset_days))
    task.completed = completed
    assert task_is_due_on(task, PLAN_DAY) is expected


def test_toolbox_copies_saved_tasks_without_touching_the_household(knowledge_base):
    toolbox = toolbox_for("plan Mochi's day", knowledge_base)
    saved = [planned for planned in toolbox.planned_tasks if planned.is_saved]
    assert {planned.task.description for planned in saved} == {
        "Morning walk", "Breakfast", "Thyroid pill", "Evening play session"
    }
    assert all(planned.source_id == SAVED_SOURCE_ID and not planned.is_movable for planned in saved)
    assert all(planned.task.due_date == PLAN_DAY for planned in saved)

    # Changing the working copy must not change the real household.
    saved[0].task.time = "23:00"
    real_times = {task.time for pet in knowledge_base.household_owner.pets for task in pet.tasks}
    assert "23:00" not in real_times


def test_new_pet_is_added_to_the_working_household(guides_only_knowledge_base):
    toolbox = toolbox_for("plan for Biscuit, my 4 month old puppy", guides_only_knowledge_base)
    assert toolbox.target_pet.name == "Biscuit"
    assert toolbox.target_pet.species == "dog"
    assert toolbox.planned_tasks == []


def test_add_task_places_the_need_at_its_preferred_time_and_records_the_call(guides_only_knowledge_base):
    toolbox = toolbox_for("plan for my 3 year old dog", guides_only_knowledge_base)
    planned = toolbox.add_task(need_by_id(toolbox, "walk"), occurrence_index=1)
    assert planned.task.description == "Evening walk"
    assert planned.task.time == "17:00"
    assert planned.source_id == "routine:dog-adult"
    assert planned.is_movable
    assert toolbox.tool_calls[-1].tool == "add_task"
    assert "Evening walk" in str(toolbox.tool_calls[-1])


def test_conflicting_pairs_and_detect_conflicts_agree(guides_only_knowledge_base):
    toolbox = toolbox_for("plan for my 3 year old dog", guides_only_knowledge_base)
    walk = toolbox.add_task(need_by_id(toolbox, "walk"), 0)  # 07:00-07:30
    meal = toolbox.add_task(need_by_id(toolbox, "meal"), 0)  # 07:30-07:40, back to back
    assert toolbox.conflicting_pairs() == []
    assert toolbox.detect_conflicts() == []

    toolbox.move_task(meal, "07:15", "test")
    assert toolbox.conflicting_pairs() == [(walk, meal)]
    assert len(toolbox.detect_conflicts()) == 1


def test_find_free_slot_ignores_the_task_being_moved(guides_only_knowledge_base):
    toolbox = toolbox_for("plan for my 3 year old dog", guides_only_knowledge_base)
    walk = toolbox.add_task(need_by_id(toolbox, "walk"), 0)  # 07:00-07:30
    assert toolbox.find_free_slot(30, "07:00", "22:00") == "07:30"
    assert toolbox.find_free_slot(30, "07:00", "22:00", ignoring=walk) == "07:00"
    # The task is put back afterwards.
    assert walk.task.completed is False


def test_find_latest_free_slot_searches_backwards(guides_only_knowledge_base):
    toolbox = toolbox_for("plan for my 3 year old dog", guides_only_knowledge_base)
    toolbox.add_task(need_by_id(toolbox, "meal"), 0)  # 07:30-07:40
    assert toolbox.find_latest_free_slot(15, "06:30", "09:00") == "08:45"
    assert toolbox.find_latest_free_slot(15, "06:30", "07:45") == "07:15"
    assert toolbox.find_latest_free_slot(60, "07:00", "07:30") is None


def test_shorten_task_never_goes_below_the_guide_minimum(guides_only_knowledge_base):
    toolbox = toolbox_for("plan for my 3 year old dog", guides_only_knowledge_base)
    walk = toolbox.add_task(need_by_id(toolbox, "walk"), 0)
    toolbox.shorten_task(walk, 1, "test")
    assert walk.task.duration_minutes == walk.min_duration_minutes == 15
    assert "shortened from 30 to 15" in walk.history[0]


def test_drop_task_removes_only_that_occurrence(guides_only_knowledge_base):
    toolbox = toolbox_for("plan for my puppy", guides_only_knowledge_base)
    potty_need = need_by_id(toolbox, "potty")
    breaks = [toolbox.add_task(potty_need, index) for index in range(potty_need.times_per_day)]
    toolbox.drop_task(breaks[2], "nobody is home")
    assert len(toolbox.active_tasks()) == 5
    assert toolbox.dropped_tasks() == [breaks[2]]
    assert len(toolbox.target_pet.tasks) == 5
    assert breaks[2].dropped_reason == "nobody is home"


def test_daily_plan_uses_the_care_time_from_the_request(guides_only_knowledge_base):
    toolbox = toolbox_for("plan for my 3 year old dog, I have 45 minutes", guides_only_knowledge_base)
    for need in toolbox.spec.needs:
        for occurrence_index in range(need.times_per_day):
            toolbox.add_task(need, occurrence_index)
    daily_plan = toolbox.build_daily_plan()
    assert daily_plan.minutes_available == 45
    assert daily_plan.minutes_used <= 45
    assert daily_plan.skipped
    assert toolbox.tool_calls[-1].tool == "build_daily_plan"


def test_weekly_saved_task_only_appears_on_its_weekday(tmp_path):
    owner = Owner("Jordan", 120)
    rex = Pet("Rex", "dog", 4)
    owner.add_pet(rex)
    rex.add_task(Task("Flea treatment", "09:00", 5, "high", "weekly", due_date=PLAN_DAY - timedelta(days=7)))
    rex.add_task(Task("Grooming appointment", "10:00", 45, "medium", "once", due_date=date(2026, 12, 25)))
    household_path = tmp_path / "household.json"
    owner.save_to_json(household_path)

    toolbox = toolbox_for("plan Rex's day", load_knowledge_base(household_path=household_path))
    assert [planned.task.description for planned in toolbox.planned_tasks] == ["Flea treatment"]
