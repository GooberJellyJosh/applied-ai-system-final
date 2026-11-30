"""Scheduler tools for the care advisor.

The advisor never edits the schedule directly. It calls the tools in this
file, and each tool records what it was asked and what it answered. That
record is the tool-call trace shown with --trace.

Most tools are thin wrappers around the original PawPal+ Scheduler:
adding a task, finding a free slot, detecting conflicts, and building the
daily plan that fits the owner's time budget.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from src.care_planner import CarePlanSpec
from src.knowledge_base import CareNeed
from src.pawpal_system import DailyPlan, Owner, Pet, Scheduler, Task

# Tasks are only placed inside these hours.
DAY_START = "06:30"
DAY_END = "22:00"

# Step used when searching backwards for a free slot.
SLOT_STEP_MINUTES = 5

# The source id given to tasks the owner had already saved.
SAVED_SOURCE_ID = "saved"


def to_minutes(clock_time: str) -> int:
    """Convert "HH:MM" to minutes after midnight."""
    hours, minutes = clock_time.split(":")
    return int(hours) * 60 + int(minutes)


def to_clock_time(minutes_after_midnight: int) -> str:
    """Convert minutes after midnight to "HH:MM"."""
    return f"{minutes_after_midnight // 60:02d}:{minutes_after_midnight % 60:02d}"


@dataclass
class PlannedTask:
    """A task in the working schedule, with the reason it is there."""

    task: Task
    source_id: str  # the guide that asked for it, or SAVED_SOURCE_ID
    is_saved: bool  # True for tasks the owner had already saved; these are never changed
    preferred_time: str  # where the guide (or the owner) first put it
    original_duration_minutes: int
    need_id: str | None = None
    occurrence_index: int = 0
    tags: list[str] = field(default_factory=list)
    why: str = ""
    fixed_time: bool = False  # True when the guide says the time must not move
    min_duration_minutes: int = 0
    max_duration_minutes: int | None = None
    max_gap_hours: int | None = None
    dropped_reason: str | None = None  # set when the task could not be scheduled at all
    history: list[str] = field(default_factory=list)  # every change made to the task

    @property
    def is_movable(self) -> bool:
        """True when the advisor is allowed to move or shorten this task."""
        return not self.is_saved and not self.fixed_time and self.dropped_reason is None

    @property
    def is_active(self) -> bool:
        """True while the task is still part of the schedule."""
        return self.dropped_reason is None

    @property
    def label(self) -> str:
        """Short description used in traces and messages."""
        return f"{self.task.time} {self.task.description}"


@dataclass
class ToolCall:
    """One call the advisor made to a scheduler tool."""

    tool: str
    arguments: str
    result: str

    def __str__(self) -> str:
        return f"{self.tool}({self.arguments}) -> {self.result}"


def task_is_due_on(task: Task, plan_date: date) -> bool:
    """True when a saved task happens on the plan date.

    Daily tasks happen every day, weekly tasks on the same weekday as their
    due date, and one-off tasks only on their due date.
    """
    if task.frequency == "daily":
        return not (task.completed and task.due_date == plan_date)
    if task.completed:
        return False
    if task.frequency == "weekly":
        return (plan_date - task.due_date).days % 7 == 0
    return task.due_date == plan_date


class SchedulerToolbox:
    """The working schedule for one plan day, and the tools that change it."""

    def __init__(self, spec: CarePlanSpec, household_owner: Owner | None = None) -> None:
        """Copy the saved household for the plan day so the real data is never touched."""
        self.spec = spec
        self.plan_date = spec.plan_date
        self.planned_tasks: list[PlannedTask] = []
        self.tool_calls: list[ToolCall] = []

        owner_name = household_owner.name if household_owner else "Owner"
        self.owner = Owner(owner_name, available_minutes=spec.care_minutes)

        # Copy every saved pet and the tasks it has on the plan day.
        for saved_pet in household_owner.pets if household_owner else []:
            pet_copy = Pet(saved_pet.name, saved_pet.species, saved_pet.age)
            self.owner.add_pet(pet_copy)
            for saved_task in saved_pet.tasks:
                if not task_is_due_on(saved_task, self.plan_date):
                    continue
                task_copy = Task(
                    saved_task.description,
                    saved_task.time,
                    saved_task.duration_minutes,
                    saved_task.priority,
                    saved_task.frequency,
                    due_date=self.plan_date,
                )
                pet_copy.add_task(task_copy)
                self.planned_tasks.append(
                    PlannedTask(
                        task=task_copy,
                        source_id=SAVED_SOURCE_ID,
                        is_saved=True,
                        preferred_time=task_copy.time,
                        original_duration_minutes=task_copy.duration_minutes,
                    )
                )

        # The pet being planned for is either one of the saved pets or a new one.
        self.target_pet = self.owner.get_pet(spec.pet_name)
        if self.target_pet is None:
            age_in_years = (spec.age_months or 0) // 12
            self.target_pet = Pet(spec.pet_name, spec.species, age_in_years)
            self.owner.add_pet(self.target_pet)

        self.scheduler = Scheduler(self.owner)

    # --- Helpers that are not tools -----------------------------------------

    def _record(self, tool: str, arguments: str, result: str) -> None:
        """Add one entry to the tool-call trace."""
        self.tool_calls.append(ToolCall(tool, arguments, result))

    def active_tasks(self) -> list[PlannedTask]:
        """Every task still in the schedule, in time order."""
        active = [planned for planned in self.planned_tasks if planned.is_active]
        return sorted(active, key=lambda planned: (planned.task.start_minutes, planned.task.description))

    def dropped_tasks(self) -> list[PlannedTask]:
        """Tasks that could not be scheduled at all."""
        return [planned for planned in self.planned_tasks if not planned.is_active]

    def planned_task_for(self, task: Task) -> PlannedTask | None:
        """Find the PlannedTask that wraps a Task object."""
        for planned in self.planned_tasks:
            if planned.task is task:
                return planned
        return None

    def saved_tasks_for_target_pet(self) -> list[PlannedTask]:
        """The target pet's own saved tasks on the plan day."""
        return [
            planned
            for planned in self.planned_tasks
            if planned.is_saved and planned.task.pet_name == self.target_pet.name
        ]

    def conflicting_pairs(self) -> list[tuple[PlannedTask, PlannedTask]]:
        """Every pair of active tasks whose time windows overlap, earlier task first."""
        active = self.active_tasks()
        pairs = []
        for first_index, first in enumerate(active):
            for second in active[first_index + 1:]:
                if second.task.start_minutes >= first.task.end_minutes:
                    break  # sorted by start, so nothing later can overlap `first`
                pairs.append((first, second))
        return pairs

    def _slot_is_free(self, start_minutes: int, duration_minutes: int, ignoring: PlannedTask | None) -> bool:
        """True when no active task overlaps the given slot."""
        end_minutes = start_minutes + duration_minutes
        for planned in self.active_tasks():
            if planned is ignoring:
                continue
            if planned.task.start_minutes < end_minutes and start_minutes < planned.task.end_minutes:
                return False
        return True

    # --- Tools ---------------------------------------------------------------

    def list_saved_tasks(self) -> list[PlannedTask]:
        """Tool: list the tasks the owner had already saved for the plan day."""
        saved = [planned for planned in self.active_tasks() if planned.is_saved]
        summary = ", ".join(f"{planned.label} ({planned.task.pet_name})" for planned in saved) or "none"
        self._record("list_saved_tasks", f"day={self.plan_date.isoformat()}", summary)
        return saved

    def add_task(self, need: CareNeed, occurrence_index: int) -> PlannedTask:
        """Tool: add one occurrence of a care need at the time its guide prefers."""
        new_task = Task(
            description=need.labels[occurrence_index],
            time=need.preferred_times[occurrence_index],
            duration_minutes=need.duration_minutes,
            priority=need.priority,
            frequency="daily",
            due_date=self.plan_date,
        )
        self.target_pet.add_task(new_task)
        planned = PlannedTask(
            task=new_task,
            source_id=need.source_id,
            is_saved=False,
            preferred_time=new_task.time,
            original_duration_minutes=new_task.duration_minutes,
            need_id=need.need_id,
            occurrence_index=occurrence_index,
            tags=list(need.tags),
            why=need.why,
            fixed_time=need.fixed_time,
            min_duration_minutes=need.min_duration_minutes,
            max_duration_minutes=need.max_duration_minutes,
            max_gap_hours=need.max_gap_hours,
        )
        self.planned_tasks.append(planned)
        self._record(
            "add_task",
            f"'{new_task.description}', time={new_task.time}, minutes={new_task.duration_minutes}, priority={new_task.priority}",
            "added",
        )
        return planned

    def detect_conflicts(self) -> list[str]:
        """Tool: ask the scheduler for every pair of overlapping tasks."""
        warnings = self.scheduler.detect_conflicts(self.scheduler.get_todays_tasks(self.plan_date))
        self._record("detect_conflicts", f"day={self.plan_date.isoformat()}", f"{len(warnings)} conflict(s)")
        return warnings

    def find_free_slot(
        self, duration_minutes: int, earliest: str, latest: str, ignoring: PlannedTask | None = None
    ) -> str | None:
        """Tool: the earliest free start between `earliest` and `latest`, or None.

        `ignoring` is the task being moved, so its current slot counts as free.
        """
        # The scheduler skips completed tasks, so marking the task done hides it for one call.
        if ignoring is not None:
            ignoring.task.completed = True
        try:
            slot = self.scheduler.find_next_available_slot(duration_minutes, self.plan_date, earliest, latest)
        finally:
            if ignoring is not None:
                ignoring.task.completed = False
        self._record("find_free_slot", f"minutes={duration_minutes}, earliest={earliest}, latest={latest}", str(slot))
        return slot

    def find_latest_free_slot(
        self, duration_minutes: int, earliest: str, latest: str, ignoring: PlannedTask | None = None
    ) -> str | None:
        """Tool: the latest free start that still ends by `latest`, or None.

        The original scheduler only searches forwards. Moving a task to just
        before a blocked window needs a search that runs backwards.
        """
        slot = None
        candidate_start = to_minutes(latest) - duration_minutes
        while candidate_start >= to_minutes(earliest):
            if self._slot_is_free(candidate_start, duration_minutes, ignoring):
                slot = to_clock_time(candidate_start)
                break
            candidate_start -= SLOT_STEP_MINUTES
        self._record(
            "find_latest_free_slot", f"minutes={duration_minutes}, earliest={earliest}, latest={latest}", str(slot)
        )
        return slot

    def move_task(self, planned: PlannedTask, new_time: str, reason: str) -> None:
        """Tool: move a task to a new start time."""
        old_time = planned.task.time
        planned.task.time = new_time
        planned.history.append(f"moved from {old_time} to {new_time}: {reason}")
        self._record("move_task", f"'{planned.task.description}', from={old_time}, to={new_time}", reason)

    def shorten_task(self, planned: PlannedTask, new_duration_minutes: int, reason: str) -> None:
        """Tool: shorten a task, never below the minimum its guide allows."""
        new_duration_minutes = max(new_duration_minutes, planned.min_duration_minutes)
        old_duration_minutes = planned.task.duration_minutes
        planned.task.duration_minutes = new_duration_minutes
        planned.history.append(f"shortened from {old_duration_minutes} to {new_duration_minutes} minutes: {reason}")
        self._record(
            "shorten_task",
            f"'{planned.task.description}', from={old_duration_minutes}, to={new_duration_minutes}",
            reason,
        )

    def drop_task(self, planned: PlannedTask, reason: str) -> None:
        """Tool: take a task out of the schedule because it cannot be placed."""
        planned.dropped_reason = reason
        planned.history.append(f"dropped: {reason}")
        # Remove by identity: two occurrences of a need can be equal field by field.
        self.target_pet.tasks = [task for task in self.target_pet.tasks if task is not planned.task]
        self._record("drop_task", f"'{planned.task.description}', time={planned.task.time}", reason)

    def build_daily_plan(self) -> DailyPlan:
        """Tool: fit the day's tasks into the owner's care time, highest priority first."""
        daily_plan = self.scheduler.generate_daily_plan(self.plan_date)
        self._record(
            "build_daily_plan",
            f"care_minutes={self.owner.available_minutes}",
            f"{len(daily_plan.scheduled)} scheduled, {len(daily_plan.skipped)} left out, "
            f"{daily_plan.minutes_used}/{daily_plan.minutes_available} minutes used",
        )
        return daily_plan
