"""The PawPal+ care advisor: an agent that plans a pet's day.

One request goes through these steps, and each step is written to the trace:

    GUARDRAIL  check the request is safe and sensible
    PARSE      read the pet, age, care time, day and away hours
    RETRIEVE   search the knowledge base
    PLAN       turn the retrieved guides into the day's care needs
    ACT        draft a schedule with the scheduler tools
    CHECK      run the self-checks on the schedule
    REVISE     fix what the checks found, then check again (up to MAX_REVISIONS times)
    SCORE      work out the confidence
    WRITE      write the answer
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from src import plan_checker
from src.app_logging import get_logger
from src.care_planner import CarePlanSpec, build_care_plan_spec
from src.guardrails import STATUS_OK, check_request
from src.knowledge_base import CareNeed, KnowledgeBase, load_emergency_signs
from src.pawpal_system import PRIORITY_RANK, DailyPlan, Owner, Pet, Task
from src.plan_checker import CheckReport, ConfidenceScore, run_checks, score_confidence
from src.request_parser import ParsedRequest, parse_request, words_the_parser_understands
from src.response_writer import STANDARD_STYLE, write_summary
from src.retriever import STOP_WORDS, RetrievalHit, Retriever, split_words
from src.scheduler_tools import DAY_END, DAY_START, PlannedTask, SchedulerToolbox, ToolCall, to_clock_time, to_minutes

# Outcomes of a request that got past the guardrail.
STATUS_PLANNED = "planned"  # a plan that passed every required check
STATUS_PARTIAL = "partial"  # a plan with a problem the advisor could not fix
STATUS_NEEDS_INFO = "needs_info"  # a pet care request that does not say what kind of pet
STATUS_UNSUPPORTED = "unsupported"  # an animal the guides do not cover
STATUS_OFF_TOPIC = "off_topic"  # nothing to do with pet care
STATUS_ERROR = "error"  # something unexpected went wrong

# The advisor revises its schedule at most this many times.
MAX_REVISIONS = 3

# A task may be moved at most this far from the time its guide prefers.
MAX_SHIFT_MINUTES = 240

# Two occurrences of the same care, such as two meals, must stay at least this far apart.
MIN_REPEAT_GAP_MINUTES = 90

# Durations are shortened in steps of this many minutes.
SHORTEN_STEP_MINUTES = 5

# Below this retrieval score a request with no pet in it is treated as off topic.
OFF_TOPIC_SIMILARITY = 0.08

NEEDS_INFO_MESSAGE = (
    "I need to know what kind of pet to plan for. Tell me the species and age, for example "
    '"Plan today for my 3 year old dog. I have 90 minutes."'
)
OFF_TOPIC_MESSAGE = (
    "I can only help plan daily care for a dog, cat or rabbit, so I am not going to guess at this one. "
    'Try something like "Plan tomorrow for my 4 month old puppy. I have 90 minutes."'
)
ERROR_MESSAGE = "Something went wrong while planning, so no plan was made. The details are in the log."


@dataclass
class TraceStep:
    """One step the advisor took, with the tool calls it made during that step."""

    stage: str
    detail: str
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class AdvisorResponse:
    """Everything the advisor produced for one request."""

    request: str
    status: str
    message: str = ""  # used when there is no plan
    style: str = STANDARD_STYLE
    parsed: ParsedRequest | None = None
    spec: CarePlanSpec | None = None
    hits: list[RetrievalHit] = field(default_factory=list)
    scheduled: list[PlannedTask] = field(default_factory=list)  # tasks in the final plan, in time order
    left_out: list[tuple[PlannedTask, str]] = field(default_factory=list)  # (task, why it is not in the plan)
    check_report: CheckReport | None = None
    confidence: ConfidenceScore | None = None
    warnings: list[str] = field(default_factory=list)
    advice: list[tuple[str, str]] = field(default_factory=list)  # (advice text, source id)
    trace: list[TraceStep] = field(default_factory=list)
    revision_count: int = 0
    minutes_used: int = 0
    summary: str = ""

    @property
    def has_plan(self) -> bool:
        """True when the response contains a schedule."""
        return self.status in (STATUS_PLANNED, STATUS_PARTIAL)

    @property
    def new_tasks(self) -> list[PlannedTask]:
        """The scheduled tasks the advisor added, as opposed to ones already saved."""
        return [planned for planned in self.scheduled if not planned.is_saved]


@dataclass
class RevisionState:
    """What the advisor has already tried, so it does not repeat a fix that did not help."""

    shortened_optional_tasks: bool = False
    shortened_essential_tasks: bool = False
    unresolvable_conflicts: set[tuple[int, int]] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)


class CareAdvisor:
    """Plans a pet's day from a plain-English request."""

    def __init__(
        self,
        knowledge_base: KnowledgeBase,
        emergency_signs: dict[str, list[str]] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        """Index the knowledge base once so each request is answered quickly."""
        self.knowledge_base = knowledge_base
        self.retriever = Retriever(knowledge_base.documents)
        self.emergency_signs = emergency_signs or load_emergency_signs()
        self.logger = logger or get_logger()

    # --- Public entry point ----------------------------------------------------

    def answer(self, request: object, today: date | None = None, style: str = STANDARD_STYLE) -> AdvisorResponse:
        """Answer one request. This never raises: unexpected errors become an error response."""
        today = today or date.today()
        self.logger.info("REQUEST %r", request)
        try:
            response = self._answer(request, today, style)
        except Exception:  # noqa: BLE001 - the owner should get a clear message, not a stack trace
            self.logger.exception("unexpected error while answering %r", request)
            response = AdvisorResponse(request=str(request), status=STATUS_ERROR, message=ERROR_MESSAGE, style=style)
        confidence_text = f"{response.confidence.value:.2f}" if response.confidence else "n/a"
        self.logger.info(
            "RESULT status=%s confidence=%s revisions=%d", response.status, confidence_text, response.revision_count
        )
        return response

    # --- The pipeline -----------------------------------------------------------

    def _answer(self, request: object, today: date, style: str) -> AdvisorResponse:
        """Run every step for one request."""
        trace: list[TraceStep] = []

        # GUARDRAIL: stop unusable, unsafe and out-of-scope input first.
        guardrail_result = check_request(request, self.emergency_signs)
        if not guardrail_result.allowed:
            trace.append(TraceStep("GUARDRAIL", f"request stopped ({guardrail_result.reason_code})"))
            self.logger.warning("GUARDRAIL stopped request: %s", guardrail_result.reason_code)
            return AdvisorResponse(
                request=guardrail_result.cleaned_request,
                status=guardrail_result.status,
                message=guardrail_result.message,
                style=style,
                trace=trace,
            )
        cleaned_request = guardrail_result.cleaned_request
        trace.append(TraceStep("GUARDRAIL", "request accepted"))
        response = AdvisorResponse(request=cleaned_request, status=STATUS_OK, style=style, trace=trace)

        # PARSE: read the facts in the request.
        parsed = parse_request(cleaned_request, today, self.knowledge_base.household_owner)
        parsed.unrecognized_words = self._find_unrecognized_words(parsed)
        response.parsed = parsed
        trace.append(TraceStep("PARSE", self._describe_parsed(parsed)))

        # RETRIEVE: search the knowledge base with the request.
        hits = self.retriever.search(parsed.retrieval_query)
        response.hits = hits
        hit_summary = ", ".join(f"{hit.document.doc_id} ({hit.similarity:.2f})" for hit in hits[:5])
        trace.append(TraceStep("RETRIEVE", hit_summary or "no documents matched"))

        # A request with no supported pet in it cannot be planned.
        if parsed.species is None:
            return self._decline_without_pet(response, parsed, hits)

        # PLAN: turn the retrieved guides into the day's care needs.
        spec = build_care_plan_spec(parsed, hits, self.knowledge_base)
        if spec is None:
            response.status = STATUS_UNSUPPORTED
            response.message = f"I do not have a care guide for a {parsed.species} yet."
            trace.append(TraceStep("PLAN", "no routine guide for this pet, declining"))
            return response
        response.spec = spec
        response.advice = list(spec.advice)
        occurrence_count = sum(need.times_per_day for need in spec.needs)
        trace.append(
            TraceStep(
                "PLAN",
                f"{len(spec.needs)} care needs ({occurrence_count} tasks) from {', '.join(spec.source_ids())}; "
                f"care time {spec.care_minutes} min"
                + (f"; {len(spec.changes)} adjustment(s) from the guides" if spec.changes else ""),
            )
        )

        # ACT: draft the schedule at the times the guides prefer.
        toolbox = SchedulerToolbox(spec, self.knowledge_base.household_owner)
        draft_detail = self._draft_schedule(spec, toolbox)
        daily_plan = toolbox.build_daily_plan()
        trace.append(TraceStep("ACT", draft_detail, list(toolbox.tool_calls)))

        # CHECK and REVISE: check the schedule, fix what failed, and check again.
        report = run_checks(spec, toolbox, daily_plan)
        trace.append(TraceStep("CHECK", self._describe_report(report)))
        revision_state = RevisionState()
        while response.revision_count < MAX_REVISIONS and self._needs_revision(report):
            tool_calls_before = len(toolbox.tool_calls)
            actions = self._revise(report, spec, toolbox, daily_plan, revision_state)
            if not actions:
                break  # nothing left that the advisor knows how to fix
            response.revision_count += 1
            daily_plan = toolbox.build_daily_plan()
            trace.append(TraceStep("REVISE", "; ".join(actions), toolbox.tool_calls[tool_calls_before:]))
            self.logger.info("REVISE round %d: %s", response.revision_count, "; ".join(actions))
            report = run_checks(spec, toolbox, daily_plan)
            trace.append(TraceStep("CHECK", self._describe_report(report)))

        # Collect the final schedule and everything that did not make it in.
        response.check_report = report
        response.status = STATUS_PLANNED if report.all_required_passed else STATUS_PARTIAL
        response.minutes_used = daily_plan.minutes_used
        self._collect_schedule(response, toolbox, daily_plan)
        self._collect_warnings(response, parsed, spec, report, revision_state)

        # SCORE: how much should the owner trust this plan?
        response.confidence = score_confidence(parsed, spec, report, toolbox, daily_plan, response.revision_count)
        trace.append(
            TraceStep(
                "SCORE",
                f"confidence {response.confidence.value:.2f} ({response.confidence.level}) from {response.confidence.parts}"
                + (f"; capped because {', '.join(response.confidence.caps_applied)}" if response.confidence.caps_applied else ""),
            )
        )

        # WRITE: put the answer into words.
        response.summary = write_summary(response, style)
        trace.append(TraceStep("WRITE", f"summary written in the {style} style"))
        if not report.all_required_passed:
            self.logger.warning("CHECKS still failing: %s", ", ".join(report.failed_required_names))
        return response

    # --- Steps ------------------------------------------------------------------

    def _decline_without_pet(
        self, response: AdvisorResponse, parsed: ParsedRequest, hits: list[RetrievalHit]
    ) -> AdvisorResponse:
        """Explain why there is no plan when the request names no supported pet."""
        if parsed.unsupported_species:
            species_names = [f"{species}s" for species in self.knowledge_base.supported_species()]
            supported = ", ".join(species_names[:-1]) + f" and {species_names[-1]}"
            response.status = STATUS_UNSUPPORTED
            response.message = (
                f"I do not have a care guide for a {parsed.unsupported_species} yet, so I am not going to guess. "
                f"I can plan for {supported}."
            )
            detail = f"no guide for '{parsed.unsupported_species}', declining"
        elif hits and hits[0].similarity >= OFF_TOPIC_SIMILARITY:
            # The request sounds like pet care but does not say which animal.
            response.status = STATUS_NEEDS_INFO
            response.message = NEEDS_INFO_MESSAGE
            detail = "the request is about pet care but names no pet, asking for the species"
        else:
            response.status = STATUS_OFF_TOPIC
            response.message = OFF_TOPIC_MESSAGE
            detail = "the request is not about pet care, declining to guess"
        response.trace.append(TraceStep("PLAN", detail))
        self.logger.info("DECLINED %s", response.status)
        return response

    def _find_unrecognized_words(self, parsed: ParsedRequest) -> list[str]:
        """List the words in the request that neither the parser nor any guide understands.

        These are how the advisor notices that part of a request went over its
        head, for example a symptom that no health note mentions.
        """
        understood_by_parser = words_the_parser_understands(parsed)
        unrecognized = []
        for word in split_words(parsed.original_text):
            is_content_word = word.isalpha() and len(word) > 2 and word not in STOP_WORDS
            if not is_content_word or word in understood_by_parser or self.retriever.knows(word):
                continue
            if word not in unrecognized:
                unrecognized.append(word)
        return unrecognized

    @staticmethod
    def _describe_parsed(parsed: ParsedRequest) -> str:
        """One line saying what the parser understood."""
        facts = [
            f"pet={parsed.pet_name or 'unnamed'}",
            f"species={parsed.species}",
            f"life_stage={parsed.life_stage}",
            f"age_months={parsed.age_months}",
            f"care_minutes={parsed.care_minutes}",
            f"day={parsed.plan_date.isoformat()}",
        ]
        if parsed.owner_away_window:
            facts.append(f"away={parsed.owner_away_window[0]}-{parsed.owner_away_window[1]}")
        if parsed.unrecognized_words:
            facts.append(f"unrecognized={parsed.unrecognized_words}")
        return ", ".join(facts)

    @staticmethod
    def _describe_report(report: CheckReport) -> str:
        """One line saying how the checks went."""
        line = report.summary()
        notes = [f"{note.name}: {note.detail}" for note in report.advisory_notes]
        if notes:
            line += "; notes: " + "; ".join(notes)
        return line

    @staticmethod
    def _find_covering_need(saved_task: Task, needs: list[CareNeed]) -> CareNeed | None:
        """Return the care need a saved task already covers, judged by its description."""
        description = saved_task.description.lower()
        for need in needs:
            if any(keyword in description for keyword in need.match_keywords):
                return need
        return None

    def _draft_schedule(self, spec: CarePlanSpec, toolbox: SchedulerToolbox) -> str:
        """Place every care need at its preferred time, skipping what the owner already has saved."""
        toolbox.list_saved_tasks()

        # Work out which occurrences are already covered by the pet's saved tasks.
        covered_occurrences: dict[str, set[int]] = {need.need_id: set() for need in spec.needs}
        covered_count = 0
        for saved in toolbox.saved_tasks_for_target_pet():
            need = self._find_covering_need(saved.task, spec.needs)
            if need is None:
                continue
            open_indexes = [index for index in range(need.times_per_day) if index not in covered_occurrences[need.need_id]]
            if not open_indexes:
                continue
            # The saved task stands in for the occurrence whose preferred time is closest to it.
            closest_index = min(
                open_indexes,
                key=lambda index: abs(to_minutes(need.preferred_times[index]) - saved.task.start_minutes),
            )
            covered_occurrences[need.need_id].add(closest_index)
            covered_count += 1
            # Give the saved task the need's details so the checks can hold it to the guide.
            saved.need_id = need.need_id
            saved.occurrence_index = closest_index
            saved.tags = list(need.tags)
            saved.max_duration_minutes = need.max_duration_minutes
            saved.max_gap_hours = need.max_gap_hours
            saved.why = "already in your saved schedule"

        added_count = 0
        for need in spec.needs:
            for occurrence_index in range(need.times_per_day):
                if occurrence_index not in covered_occurrences[need.need_id]:
                    toolbox.add_task(need, occurrence_index)
                    added_count += 1

        detail = f"drafted {added_count} task(s) at the times the guides prefer"
        if covered_count:
            detail += f"; {covered_count} saved task(s) already cover part of the routine"
        return detail

    @staticmethod
    def _needs_revision(report: CheckReport) -> bool:
        """True when a required check failed or optional care was left out."""
        return not report.all_required_passed or report.failed(plan_checker.EVERYTHING_FITS_CARE_TIME)

    def _revise(
        self,
        report: CheckReport,
        spec: CarePlanSpec,
        toolbox: SchedulerToolbox,
        daily_plan: DailyPlan,
        state: RevisionState,
    ) -> list[str]:
        """Apply a fix for each failed check and return a description of what was done."""
        actions: list[str] = []

        # Overlapping tasks: move the less important one of each pair.
        if report.failed(plan_checker.NO_TIME_CONFLICTS):
            toolbox.detect_conflicts()
            actions.extend(self._resolve_conflicts(spec, toolbox, state))

        # Tasks inside blocked hours or outside the day: move them out.
        if report.failed(plan_checker.OUTSIDE_BLOCKED_HOURS):
            for planned, window_text in plan_checker.blocked_window_violations(spec, toolbox):
                if planned.is_movable:
                    actions.append(self._relocate(planned, spec, toolbox, f"it was inside blocked hours {window_text}"))
                    continue
                # A task with a fixed time, such as insulin, stays put and the owner is told.
                fixed_time_warning = (
                    f"'{planned.task.description}' must stay at {planned.task.time}, "
                    f"which is inside blocked hours {window_text}."
                )
                if fixed_time_warning not in state.warnings:
                    state.warnings.append(fixed_time_warning)
        if report.failed(plan_checker.INSIDE_DAY_HOURS):
            for planned in plan_checker.tasks_outside_day_hours(toolbox):
                if planned.is_movable:
                    actions.append(self._relocate(planned, spec, toolbox, f"it was outside {DAY_START}-{DAY_END}"))

        # Sessions longer than the guide allows: cut them to the limit.
        if report.failed(plan_checker.SESSION_LIMITS_RESPECTED):
            for planned in plan_checker.tasks_over_session_limit(toolbox, saved=False):
                toolbox.shorten_task(planned, planned.max_duration_minutes, "longer than the guide allows")
                actions.append(f"cut '{planned.task.description}' to {planned.task.duration_minutes} min")

        # Too much care for the time available: shorten optional tasks first, essential tasks second.
        essential_missing_for_time = any(
            planned.is_active for planned in plan_checker.essential_tasks_missing(toolbox, daily_plan)
        )
        optional_left_out = report.failed(plan_checker.EVERYTHING_FITS_CARE_TIME)
        if (optional_left_out or essential_missing_for_time) and not state.shortened_optional_tasks:
            state.shortened_optional_tasks = True
            actions.extend(self._shorten_to_fit(toolbox, priorities=("low", "medium")))
        elif essential_missing_for_time and not state.shortened_essential_tasks:
            state.shortened_essential_tasks = True
            actions.extend(self._shorten_to_fit(toolbox, priorities=("high",)))

        return [action for action in actions if action]

    def _resolve_conflicts(self, spec: CarePlanSpec, toolbox: SchedulerToolbox, state: RevisionState) -> list[str]:
        """Move one task out of every overlapping pair that the advisor is allowed to change."""
        actions = []
        while True:
            open_pairs = [
                pair
                for pair in toolbox.conflicting_pairs()
                if (id(pair[0]), id(pair[1])) not in state.unresolvable_conflicts
            ]
            if not open_pairs:
                break
            first, second = open_pairs[0]
            movable = [planned for planned in (first, second) if planned.is_movable]
            if not movable:
                # Both tasks are saved or fixed in time, so the clash can only be reported.
                state.unresolvable_conflicts.add((id(first), id(second)))
                if not (first.is_saved and second.is_saved):
                    state.warnings.append(
                        f"'{first.label}' and '{second.label}' overlap, and neither can be moved."
                    )
                continue
            # Move the lower-priority task; when priorities tie, move the later one.
            task_to_move = max(movable, key=lambda planned: (PRIORITY_RANK[planned.task.priority], planned is second))
            other_task = second if task_to_move is first else first
            actions.append(
                self._relocate(task_to_move, spec, toolbox, f"it overlapped '{other_task.task.description}'")
            )
        return actions

    @staticmethod
    def _allowed_ranges(planned: PlannedTask, spec: CarePlanSpec) -> list[tuple[int, int]]:
        """The parts of the day, in minutes, where this task may be placed."""
        ranges = [(to_minutes(DAY_START), to_minutes(DAY_END))]
        for window in spec.blocked_windows:
            if not window.applies_to(planned.tags):
                continue
            window_start, window_end = to_minutes(window.start), to_minutes(window.end)
            remaining = []
            for range_start, range_end in ranges:
                # Keep whatever lies before the window and whatever lies after it.
                if range_start < window_start:
                    remaining.append((range_start, min(range_end, window_start)))
                if range_end > window_end:
                    remaining.append((max(range_start, window_end), range_end))
            ranges = remaining
        return [(range_start, range_end) for range_start, range_end in ranges if range_end > range_start]

    @staticmethod
    def _too_close_to_same_care(planned: PlannedTask, candidate_start: int, toolbox: SchedulerToolbox) -> bool:
        """True when the slot would bunch two occurrences of the same care together."""
        for other in toolbox.active_tasks():
            if other is planned or other.need_id != planned.need_id or planned.need_id is None:
                continue
            if abs(other.task.start_minutes - candidate_start) < MIN_REPEAT_GAP_MINUTES:
                return True
        return False

    def _relocate(self, planned: PlannedTask, spec: CarePlanSpec, toolbox: SchedulerToolbox, reason: str) -> str:
        """Move a task to the free slot nearest its preferred time, or drop it if there is none."""
        duration = planned.task.duration_minutes
        preferred_start = to_minutes(planned.preferred_time)
        allowed_ranges = self._allowed_ranges(planned, spec)
        candidate_starts: list[int] = []

        # Look forwards: the earliest free slot at or after the preferred time.
        for range_start, range_end in allowed_ranges:
            if range_end <= preferred_start:
                continue
            slot = toolbox.find_free_slot(
                duration, to_clock_time(max(range_start, preferred_start)), to_clock_time(range_end), ignoring=planned
            )
            if slot is not None:
                candidate_starts.append(to_minutes(slot))
                break

        # Look backwards: the latest free slot that ends by the preferred time.
        for range_start, range_end in reversed(allowed_ranges):
            if range_start >= preferred_start:
                continue
            slot = toolbox.find_latest_free_slot(
                duration, to_clock_time(range_start), to_clock_time(min(range_end, preferred_start)), ignoring=planned
            )
            if slot is not None:
                candidate_starts.append(to_minutes(slot))
                break

        # Keep slots that are close enough and do not bunch the same care together.
        acceptable_starts = [
            candidate_start
            for candidate_start in candidate_starts
            if abs(candidate_start - preferred_start) <= MAX_SHIFT_MINUTES
            and not self._too_close_to_same_care(planned, candidate_start, toolbox)
        ]
        if acceptable_starts:
            new_start = min(acceptable_starts, key=lambda start: (abs(start - preferred_start), start))
            old_time = planned.task.time
            toolbox.move_task(planned, to_clock_time(new_start), reason)
            return f"moved '{planned.task.description}' from {old_time} to {planned.task.time} because {reason}"

        drop_reason = f"no free time near {planned.preferred_time}: {reason}"
        toolbox.drop_task(planned, drop_reason)
        return f"could not place '{planned.task.description}' ({planned.preferred_time}) because {reason}"

    @staticmethod
    def _shorten_to_fit(toolbox: SchedulerToolbox, priorities: tuple[str, ...]) -> list[str]:
        """Shorten tasks of the given priorities until the day fits the care time, or they hit their minimums."""
        care_minutes = toolbox.owner.available_minutes
        active = toolbox.active_tasks()
        if priorities == ("high",):
            # Essential tasks only need to fit among themselves; optional ones are left out first.
            minutes_needed = sum(planned.task.duration_minutes for planned in active if planned.task.priority == "high")
        else:
            minutes_needed = sum(planned.task.duration_minutes for planned in active)
        minutes_over = minutes_needed - care_minutes
        if minutes_over <= 0:
            return []

        # Shorten the least important tasks first, and among those the ones with the most to give.
        shortenable = [
            planned
            for planned in active
            if planned.is_movable
            and planned.task.priority in priorities
            and planned.task.duration_minutes > planned.min_duration_minutes
        ]
        shortenable.sort(
            key=lambda planned: (
                -PRIORITY_RANK[planned.task.priority],
                -(planned.task.duration_minutes - planned.min_duration_minutes),
                planned.task.start_minutes,
            )
        )
        # Take one step off each task in turn, so the cut is shared instead of falling on one task.
        original_durations = {id(planned): planned.task.duration_minutes for planned in shortenable}
        new_durations = dict(original_durations)
        minutes_still_over = minutes_over
        while minutes_still_over > 0:
            cut_this_round = 0
            for planned in shortenable:
                spare_minutes = new_durations[id(planned)] - planned.min_duration_minutes
                if minutes_still_over <= 0 or spare_minutes <= 0:
                    continue
                cut_minutes = min(SHORTEN_STEP_MINUTES, spare_minutes)
                new_durations[id(planned)] -= cut_minutes
                minutes_still_over -= cut_minutes
                cut_this_round += cut_minutes
            if cut_this_round == 0:
                break  # every task is already at its minimum length

        actions = []
        for planned in shortenable:
            old_duration = original_durations[id(planned)]
            new_duration = new_durations[id(planned)]
            if new_duration == old_duration:
                continue
            toolbox.shorten_task(planned, new_duration, f"the day was {minutes_over} min over the care time")
            actions.append(
                f"shortened '{planned.task.description}' from {old_duration} to {new_duration} min to fit the care time"
            )
        return actions

    # --- Collecting the result ------------------------------------------------

    @staticmethod
    def _collect_schedule(response: AdvisorResponse, toolbox: SchedulerToolbox, daily_plan: DailyPlan) -> None:
        """Split the working schedule into what is planned and what was left out."""
        scheduled_task_ids = {id(task) for task in daily_plan.scheduled}
        for planned in toolbox.active_tasks():
            if id(planned.task) in scheduled_task_ids:
                response.scheduled.append(planned)
            else:
                response.left_out.append((planned, f"did not fit in {daily_plan.minutes_available} minutes of care time"))
        for planned in toolbox.dropped_tasks():
            response.left_out.append((planned, planned.dropped_reason or "could not be scheduled"))

    @staticmethod
    def _collect_warnings(
        response: AdvisorResponse,
        parsed: ParsedRequest,
        spec: CarePlanSpec,
        report: CheckReport,
        state: RevisionState,
    ) -> None:
        """Gather everything the owner should be told about the limits of this plan."""
        response.warnings.extend(parsed.warnings)
        if spec.age_was_assumed:
            response.warnings.append(
                f"You did not give an age, so I planned for an adult {spec.species}. Tell me the age for a better plan."
            )
        if spec.care_minutes_source == "household":
            response.warnings.append(
                f"You did not say how much time you have, so I used the {spec.care_minutes} minutes saved in your household."
            )
        elif spec.care_minutes_source == "default":
            response.warnings.append(
                f"You did not say how much time you have, so I assumed {spec.care_minutes} minutes."
            )
        if len(parsed.unrecognized_words) >= plan_checker.UNRECOGNIZED_WORDS_THAT_MATTER:
            response.warnings.append(
                f"I did not recognize these words: {', '.join(parsed.unrecognized_words)}. If they describe a health "
                "problem or a special situation, this plan does not account for it."
            )
        response.warnings.extend(state.warnings)

        # Required checks that still fail are the most important thing to tell the owner.
        for check_result in report.required_results:
            if not check_result.passed:
                response.warnings.append(f"Check failed ({check_result.name}): {check_result.detail}.")
        saved_schedule_note = report.result(plan_checker.SAVED_SCHEDULE_IS_CLEAN)
        if saved_schedule_note is not None and not saved_schedule_note.passed:
            response.warnings.append(f"In your saved schedule: {saved_schedule_note.detail}. I did not change saved tasks.")


def save_plan_to_household(response: AdvisorResponse, household_path: str | Path) -> int:
    """Write the tasks the advisor added into the owner's saved household file.

    This is the human approval step: nothing is saved unless the owner asks
    for it after reading the plan. Returns the number of tasks saved.
    """
    if not response.has_plan or response.spec is None:
        return 0
    path = Path(household_path)
    owner = Owner.load_from_json(path) if path.exists() else Owner("Owner", response.spec.care_minutes)

    pet = owner.get_pet(response.spec.pet_name)
    if pet is None:
        pet = Pet(response.spec.pet_name, response.spec.species, (response.spec.age_months or 0) // 12)
        owner.add_pet(pet)

    for planned in response.new_tasks:
        pet.add_task(
            Task(
                planned.task.description,
                planned.task.time,
                planned.task.duration_minutes,
                planned.task.priority,
                planned.task.frequency,
                due_date=planned.task.due_date,
            )
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    owner.save_to_json(path)
    return len(response.new_tasks)
