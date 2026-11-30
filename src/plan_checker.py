"""Self-check and confidence scoring for the care advisor.

After every draft or revision the advisor runs these checks on its own
schedule. A failed required check sends the plan back for revision. Advisory
checks never fail a plan; they turn into notes and warnings for the owner.

The confidence score combines how well the request was understood, how well
the guides matched, how much of the needed care was scheduled, and how many
checks passed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.care_planner import CarePlanSpec
from src.pawpal_system import DailyPlan
from src.request_parser import ParsedRequest
from src.scheduler_tools import DAY_END, DAY_START, PlannedTask, SchedulerToolbox, to_minutes

# Names of the checks, used by the advisor to choose a fix.
NO_TIME_CONFLICTS = "no_time_conflicts"
OUTSIDE_BLOCKED_HOURS = "outside_blocked_hours"
ESSENTIAL_CARE_FITS = "essential_care_fits"
PLAN_IS_NOT_EMPTY = "plan_is_not_empty"
SESSION_LIMITS_RESPECTED = "session_limits_respected"
CARE_SPACING_OK = "care_spacing_ok"
EVERY_TASK_CITES_A_GUIDE = "every_task_cites_a_guide"
INSIDE_DAY_HOURS = "inside_day_hours"
SAVED_TASKS_UNCHANGED = "saved_tasks_unchanged"
EVERYTHING_FITS_CARE_TIME = "everything_fits_care_time"  # advisory
SAVED_SCHEDULE_IS_CLEAN = "saved_schedule_is_clean"  # advisory

# How much each priority counts when measuring how much care was scheduled.
PRIORITY_WEIGHT = {"high": 3, "medium": 2, "low": 1}

# Confidence settings.
CONFIDENCE_WEIGHTS = {
    "request_understanding": 0.30,
    "retrieval_strength": 0.20,
    "care_coverage": 0.30,
    "checks_passed": 0.20,
}
STRONG_RETRIEVAL_SIMILARITY = 0.40  # a routine guide matching this well counts as a full match
PENALTY_PER_UNRECOGNIZED_WORD = 0.10
MAX_UNRECOGNIZED_PENALTY = 0.40
UNRECOGNIZED_WORDS_THAT_MATTER = 2  # one stray word is ignored; two or more get a warning and a cap
PENALTY_PER_REVISION = 0.03
MAX_REVISION_PENALTY = 0.09
CAP_WHEN_A_CHECK_FAILED = 0.45
CAP_WHEN_AGE_WAS_ASSUMED = 0.70
CAP_WHEN_SEVERAL_PETS = 0.60
CAP_WHEN_WORDS_WERE_NOT_RECOGNIZED = 0.70
HIGH_CONFIDENCE = 0.75
MEDIUM_CONFIDENCE = 0.50


@dataclass
class CheckResult:
    """The outcome of one check."""

    name: str
    passed: bool
    detail: str
    required: bool = True  # advisory checks have required=False


@dataclass
class CheckReport:
    """Every check result from one pass over the schedule."""

    results: list[CheckResult] = field(default_factory=list)

    def result(self, name: str) -> CheckResult | None:
        """Return the result of one check by name."""
        for check_result in self.results:
            if check_result.name == name:
                return check_result
        return None

    def failed(self, name: str) -> bool:
        """True when the named check ran and did not pass."""
        check_result = self.result(name)
        return check_result is not None and not check_result.passed

    @property
    def required_results(self) -> list[CheckResult]:
        return [check_result for check_result in self.results if check_result.required]

    @property
    def required_total(self) -> int:
        return len(self.required_results)

    @property
    def required_passed(self) -> int:
        return sum(1 for check_result in self.required_results if check_result.passed)

    @property
    def failed_required_names(self) -> list[str]:
        return [check_result.name for check_result in self.required_results if not check_result.passed]

    @property
    def advisory_notes(self) -> list[CheckResult]:
        """Advisory checks that found something worth telling the owner."""
        return [check_result for check_result in self.results if not check_result.required and not check_result.passed]

    @property
    def all_required_passed(self) -> bool:
        return self.required_passed == self.required_total

    def summary(self) -> str:
        """One line such as "8/9 checks passed (failed: care_spacing_ok)"."""
        line = f"{self.required_passed}/{self.required_total} checks passed"
        if self.failed_required_names:
            line += f" (failed: {', '.join(self.failed_required_names)})"
        return line


@dataclass
class ConfidenceScore:
    """How sure the advisor is about a plan, from 0 to 1."""

    value: float
    level: str  # "high", "medium" or "low"
    parts: dict[str, float]
    caps_applied: list[str] = field(default_factory=list)


def tasks_overlap_window(planned: PlannedTask, window_start: str, window_end: str) -> bool:
    """True when any part of the task falls inside the window."""
    return planned.task.start_minutes < to_minutes(window_end) and planned.task.end_minutes > to_minutes(window_start)


def blocked_window_violations(spec: CarePlanSpec, toolbox: SchedulerToolbox) -> list[tuple[PlannedTask, str]]:
    """Tasks added by the advisor that sit inside a window that applies to them."""
    violations = []
    for planned in toolbox.active_tasks():
        if planned.is_saved:
            continue  # the owner chose that time; the advisor does not second-guess it
        for window in spec.blocked_windows:
            if window.applies_to(planned.tags) and tasks_overlap_window(planned, window.start, window.end):
                violations.append((planned, f"{window.start}-{window.end} ({window.explanation})"))
                break
    return violations


def tasks_outside_day_hours(toolbox: SchedulerToolbox) -> list[PlannedTask]:
    """Tasks added by the advisor that start too early or end too late."""
    return [
        planned
        for planned in toolbox.active_tasks()
        if not planned.is_saved
        and (planned.task.start_minutes < to_minutes(DAY_START) or planned.task.end_minutes > to_minutes(DAY_END))
    ]


def tasks_over_session_limit(toolbox: SchedulerToolbox, saved: bool) -> list[PlannedTask]:
    """Tasks longer than the limit their guide sets for one session."""
    return [
        planned
        for planned in toolbox.active_tasks()
        if planned.is_saved == saved
        and planned.max_duration_minutes is not None
        and planned.task.duration_minutes > planned.max_duration_minutes
    ]


def essential_tasks_missing(toolbox: SchedulerToolbox, daily_plan: DailyPlan) -> list[PlannedTask]:
    """High-priority tasks that were dropped or did not fit the care time."""
    missing = [planned for planned in toolbox.dropped_tasks() if planned.task.priority == "high"]
    for skipped_task in daily_plan.skipped:
        if skipped_task.priority == "high":
            planned = toolbox.planned_task_for(skipped_task)
            if planned is not None:
                missing.append(planned)
    return missing


def spacing_problems(toolbox: SchedulerToolbox, daily_plan: DailyPlan) -> list[str]:
    """Describe every gap between repeated care that is longer than its guide allows."""
    # Only tasks that made it into the daily plan count; a break that was left out is not happening.
    scheduled_task_ids = {id(task) for task in daily_plan.scheduled}
    starts_by_need: dict[str, list[PlannedTask]] = {}
    for planned in toolbox.active_tasks():
        if planned.max_gap_hours is not None and planned.need_id and id(planned.task) in scheduled_task_ids:
            starts_by_need.setdefault(planned.need_id, []).append(planned)

    problems = []
    for need_tasks in starts_by_need.values():
        ordered = sorted(need_tasks, key=lambda planned: planned.task.start_minutes)
        longest_allowed_gap = ordered[0].max_gap_hours * 60
        for earlier, later in zip(ordered, ordered[1:]):
            gap_minutes = later.task.start_minutes - earlier.task.start_minutes
            if gap_minutes > longest_allowed_gap:
                problems.append(
                    f"{gap_minutes // 60}h {gap_minutes % 60:02d}m between '{earlier.task.description}' at "
                    f"{earlier.task.time} and at {later.task.time}; the guide allows {ordered[0].max_gap_hours}h"
                )
    return problems


def run_checks(spec: CarePlanSpec, toolbox: SchedulerToolbox, daily_plan: DailyPlan) -> CheckReport:
    """Run every check on the current schedule and return the report."""
    report = CheckReport()
    conflicting_pairs = toolbox.conflicting_pairs()
    # A clash between two saved tasks was there before the advisor started; it is reported, not failed.
    advisor_conflicts = [pair for pair in conflicting_pairs if not (pair[0].is_saved and pair[1].is_saved)]
    saved_conflicts = [pair for pair in conflicting_pairs if pair[0].is_saved and pair[1].is_saved]

    # 1. Nothing the advisor added overlaps anything else.
    report.results.append(
        CheckResult(
            NO_TIME_CONFLICTS,
            not advisor_conflicts,
            "no overlapping tasks"
            if not advisor_conflicts
            else "; ".join(f"'{first.label}' overlaps '{second.label}'" for first, second in advisor_conflicts),
        )
    )

    # 2. Nothing sits inside hours a guide or the owner has blocked.
    window_violations = blocked_window_violations(spec, toolbox)
    report.results.append(
        CheckResult(
            OUTSIDE_BLOCKED_HOURS,
            not window_violations,
            "no task inside blocked hours"
            if not window_violations
            else "; ".join(f"'{planned.label}' is inside {window_text}" for planned, window_text in window_violations),
        )
    )

    # 3. Every high-priority task is in the daily plan.
    missing_essentials = essential_tasks_missing(toolbox, daily_plan)
    report.results.append(
        CheckResult(
            ESSENTIAL_CARE_FITS,
            not missing_essentials,
            "every high-priority task is scheduled"
            if not missing_essentials
            else "not scheduled: " + ", ".join(f"'{planned.label}'" for planned in missing_essentials),
        )
    )

    # 4. The plan contains at least one task.
    report.results.append(
        CheckResult(
            PLAN_IS_NOT_EMPTY,
            bool(daily_plan.scheduled),
            f"{len(daily_plan.scheduled)} task(s) scheduled",
        )
    )

    # 5. No task the advisor added is longer than its guide allows.
    over_limit = tasks_over_session_limit(toolbox, saved=False)
    report.results.append(
        CheckResult(
            SESSION_LIMITS_RESPECTED,
            not over_limit,
            "every session is within its guide's limit"
            if not over_limit
            else "; ".join(
                f"'{planned.label}' is {planned.task.duration_minutes} min, limit {planned.max_duration_minutes}"
                for planned in over_limit
            ),
        )
    )

    # 6. Repeated care such as potty breaks is not spaced too far apart.
    gaps = spacing_problems(toolbox, daily_plan)
    report.results.append(CheckResult(CARE_SPACING_OK, not gaps, "repeated care is evenly spaced" if not gaps else "; ".join(gaps)))

    # 7. Every task the advisor added names the guide it came from.
    known_sources = set(spec.source_ids())
    uncited = [
        planned for planned in toolbox.active_tasks() if not planned.is_saved and planned.source_id not in known_sources
    ]
    report.results.append(
        CheckResult(
            EVERY_TASK_CITES_A_GUIDE,
            not uncited,
            "every task cites a guide" if not uncited else "no source for: " + ", ".join(planned.label for planned in uncited),
        )
    )

    # 8. Everything happens during the day.
    outside_hours = tasks_outside_day_hours(toolbox)
    report.results.append(
        CheckResult(
            INSIDE_DAY_HOURS,
            not outside_hours,
            f"every task is between {DAY_START} and {DAY_END}"
            if not outside_hours
            else "outside day hours: " + ", ".join(planned.label for planned in outside_hours),
        )
    )

    # 9. The owner's saved tasks were not moved or shortened.
    changed_saved = [
        planned
        for planned in toolbox.planned_tasks
        if planned.is_saved
        and (planned.task.time != planned.preferred_time or planned.task.duration_minutes != planned.original_duration_minutes)
    ]
    report.results.append(
        CheckResult(
            SAVED_TASKS_UNCHANGED,
            not changed_saved,
            "saved tasks were left as they were"
            if not changed_saved
            else "changed: " + ", ".join(planned.label for planned in changed_saved),
        )
    )

    # Advisory: did everything fit, or was optional care left out?
    left_out_count = len(daily_plan.skipped) + len(toolbox.dropped_tasks())
    report.results.append(
        CheckResult(
            EVERYTHING_FITS_CARE_TIME,
            left_out_count == 0,
            "everything fits" if left_out_count == 0 else f"{left_out_count} task(s) left out",
            required=False,
        )
    )

    # Advisory: problems in the owner's saved schedule that the advisor will not change.
    saved_problems = [f"'{first.label}' overlaps '{second.label}'" for first, second in saved_conflicts]
    saved_problems.extend(
        f"'{planned.task.description}' is {planned.task.duration_minutes} min, "
        f"but the guide suggests at most {planned.max_duration_minutes}"
        for planned in tasks_over_session_limit(toolbox, saved=True)
    )
    report.results.append(
        CheckResult(
            SAVED_SCHEDULE_IS_CLEAN,
            not saved_problems,
            "saved tasks have no problems" if not saved_problems else "; ".join(saved_problems),
            required=False,
        )
    )
    return report


def care_coverage(toolbox: SchedulerToolbox, daily_plan: DailyPlan) -> float:
    """Share of the care the guides asked for that is in the daily plan, weighted by priority."""
    scheduled_task_ids = {id(task) for task in daily_plan.scheduled}
    wanted_weight = 0
    scheduled_weight = 0
    for planned in toolbox.planned_tasks:
        if planned.is_saved and planned.need_id is None:
            continue  # a saved task unrelated to the guides, such as another pet's walk
        weight = PRIORITY_WEIGHT[planned.task.priority]
        wanted_weight += weight
        if planned.is_active and id(planned.task) in scheduled_task_ids:
            scheduled_weight += weight
    return scheduled_weight / wanted_weight if wanted_weight else 0.0


def score_confidence(
    parsed: ParsedRequest,
    spec: CarePlanSpec,
    report: CheckReport,
    toolbox: SchedulerToolbox,
    daily_plan: DailyPlan,
    revision_count: int,
) -> ConfidenceScore:
    """Score how much the owner should trust this plan."""
    # --- How well the request was understood.
    request_understanding = 1.0
    if spec.age_was_assumed:
        request_understanding -= 0.35
    if spec.care_minutes_was_assumed:
        request_understanding -= 0.15
    if parsed.mentions_several_pets:
        request_understanding -= 0.25
    # Words nothing in the system understood may be the most important part of the request.
    request_understanding -= min(
        len(parsed.unrecognized_words) * PENALTY_PER_UNRECOGNIZED_WORD, MAX_UNRECOGNIZED_PENALTY
    )
    request_understanding = max(request_understanding, 0.0)

    # --- How well the routine guide matched the request.
    routine_similarity = spec.sources[0].similarity if spec.sources else 0.0
    retrieval_strength = min(1.0, routine_similarity / STRONG_RETRIEVAL_SIMILARITY)

    parts = {
        "request_understanding": round(request_understanding, 2),
        "retrieval_strength": round(retrieval_strength, 2),
        "care_coverage": round(care_coverage(toolbox, daily_plan), 2),
        "checks_passed": round(report.required_passed / report.required_total, 2) if report.required_total else 0.0,
    }
    value = sum(CONFIDENCE_WEIGHTS[part_name] * part_value for part_name, part_value in parts.items())

    # --- A plan that needed revising is a little less certain than one that worked first time.
    value -= min(revision_count * PENALTY_PER_REVISION, MAX_REVISION_PENALTY)

    # --- Hard limits for situations where a high score would be misleading.
    caps_applied = []
    if not report.all_required_passed:
        value = min(value, CAP_WHEN_A_CHECK_FAILED)
        caps_applied.append("a check failed")
    if parsed.mentions_several_pets:
        value = min(value, CAP_WHEN_SEVERAL_PETS)
        caps_applied.append("only one of several pets was planned")
    if spec.age_was_assumed:
        value = min(value, CAP_WHEN_AGE_WAS_ASSUMED)
        caps_applied.append("the pet's age was assumed")
    if len(parsed.unrecognized_words) >= UNRECOGNIZED_WORDS_THAT_MATTER:
        value = min(value, CAP_WHEN_WORDS_WERE_NOT_RECOGNIZED)
        caps_applied.append("some words were not recognized")

    value = round(max(0.0, min(1.0, value)), 2)
    if value >= HIGH_CONFIDENCE:
        level = "high"
    elif value >= MEDIUM_CONFIDENCE:
        level = "medium"
    else:
        level = "low"
    return ConfidenceScore(value, level, parts, caps_applied)
