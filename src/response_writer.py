"""Response writers for the care advisor.

Turns an AdvisorResponse into text. There are two summary styles:

    standard   - a short paragraph that explains the plan and quotes the guide
    checklist  - a strict "fridge checklist" with one tick box per task

The checklist style has fixed rules (see CHECKLIST_RULES). Every checklist is
checked against them before it is shown, and style_report.py measures how
differently the two styles behave.

Everything written here comes from the plan and the retrieved guides. Nothing
is invented at this stage.
"""

from __future__ import annotations

import re
import textwrap
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # only needed for type hints; avoids a circular import
    from src.advisor import AdvisorResponse
    from src.scheduler_tools import PlannedTask

STANDARD_STYLE = "standard"
CHECKLIST_STYLE = "checklist"
STYLES = (STANDARD_STYLE, CHECKLIST_STYLE)

# Width of the wrapped text in the command line output.
OUTPUT_WIDTH = 88

# --- Checklist style rules -----------------------------------------------------
CHECKLIST_MAX_LINE_LENGTH = 60
CHECKLIST_MAX_TASK_LINES = 16
CHECKLIST_HEADER_PATTERN = re.compile(r"^[A-Z]{3} [A-Z]{3} \d{2} FOR [A-Z0-9 '\-]+$")
CHECKLIST_TASK_PATTERN = re.compile(r"^\[ \] \d{2}:\d{2} .+ \(\d+ min\)$")
CHECKLIST_OVERFLOW_PATTERN = re.compile(r"^\[ \] \+\d+ more in the full plan$")
CHECKLIST_NOTE_PREFIX = "Note: "
CHECKLIST_RULES = (
    "the first line is an upper-case header: DAY MON DD FOR NAME",
    'every task line reads "[ ] HH:MM Task (N min)"',
    f"no line is longer than {CHECKLIST_MAX_LINE_LENGTH} characters",
    f"at most {CHECKLIST_MAX_TASK_LINES} task lines",
    "no scores, similarities or guide ids",
    'the last line is one short "Note:"',
)


def _age_text(age_months: int | None) -> str:
    """Describe an age in months or years, or return an empty string when unknown."""
    if age_months is None:
        return ""
    if age_months < 24:
        return f"{age_months} month old "
    return f"{age_months // 12} year old "


def describe_pet(response: AdvisorResponse) -> str:
    """Describe the pet in a few words, such as "Biscuit, a 4 month old puppy"."""
    spec = response.spec
    stage_name = spec.life_stage_name
    # "puppy" and "kitten" already name the species; other stages need it spelled out.
    kind = stage_name if stage_name in ("puppy", "kitten") else f"{stage_name} {spec.species}"
    description = f"{_age_text(spec.age_months)}{kind}"
    # A pet with no name is called "Your dog" in the schedule; in a sentence that reads better as "your ... dog".
    if spec.pet_name.startswith("Your "):
        return f"your {description}"
    article = "an" if description[0] in "aeiou8" else "a"
    return f"{spec.pet_name}, {article} {description}"


def _count_revision_actions(response: AdvisorResponse) -> str:
    """Summarize what the revisions did, such as "moved 2 tasks and shortened 1"."""
    moved = shortened = dropped = 0
    for planned, _ in [(task, None) for task in response.scheduled] + response.left_out:
        for change in planned.history:
            if change.startswith("moved"):
                moved += 1
            elif change.startswith("shortened"):
                shortened += 1
            elif change.startswith("dropped"):
                dropped += 1
    parts = []
    for count, verb in ((moved, "moved"), (shortened, "shortened"), (dropped, "could not place")):
        if count:
            parts.append(f"{verb} {count} task{'s' if count != 1 else ''}")
    return ", ".join(parts)


def write_standard_summary(response: AdvisorResponse) -> str:
    """Write a short paragraph that explains the plan and quotes the guide behind it."""
    spec = response.spec
    routine_source = spec.sources[0]
    note_titles = [source.title.lower() for source in spec.sources if source.source in ("health", "situation")]

    sentences = [
        f'I planned {spec.plan_date:%a %b %d} for {describe_pet(response)}, starting from the guide '
        f'"{routine_source.title}"' + (f" and the notes on {', '.join(note_titles)}." if note_titles else ".")
    ]
    # Quote the guide so the owner can see what the plan is based on.
    routine_summary = next(
        (hit.document.summary for hit in response.hits if hit.document.doc_id == routine_source.doc_id), ""
    )
    if routine_summary:
        sentences.append(f"The knowledge base says: {routine_summary}")

    care_minutes = spec.care_minutes
    sentences.append(
        f"The plan has {len(response.scheduled)} tasks and uses {response.minutes_used} of your "
        f"{care_minutes} minutes of care time."
    )
    if response.revision_count:
        revision_actions = _count_revision_actions(response)
        times = "once" if response.revision_count == 1 else f"{response.revision_count} times"
        sentences.append(
            f"I revised my first draft {times}" + (f": {revision_actions}." if revision_actions else ".")
        )
    if response.left_out:
        left_out_names = sorted({planned.task.description for planned, _ in response.left_out})
        sentences.append(f"Left out: {', '.join(left_out_names)}.")
    if not response.check_report.all_required_passed:
        sentences.append("This plan still has a problem I could not fix, so read the warnings below.")
    elif response.confidence and response.confidence.level == "low":
        sentences.append("My confidence is low, so treat this plan as a rough guess.")
    return " ".join(sentences)


def _checklist_task_line(planned: PlannedTask, planned_pet_name: str) -> str:
    """Write one checklist line, shortening the task name if the line would be too long."""
    prefix = f"[ ] {planned.task.time} "
    suffix = f" ({planned.task.duration_minutes} min)"
    room_for_name = CHECKLIST_MAX_LINE_LENGTH - len(prefix) - len(suffix)
    task_name = planned.task.description
    # The header names one pet, so a task that belongs to another pet says whose it is.
    if planned.task.pet_name != planned_pet_name:
        task_name = f"{planned.task.pet_name}: {task_name}"
    if len(task_name) > room_for_name:
        task_name = task_name[: room_for_name - 3].rstrip() + "..."
    return f"{prefix}{task_name}{suffix}"


def write_checklist(response: AdvisorResponse) -> str:
    """Write the plan as a fridge checklist that follows CHECKLIST_RULES."""
    spec = response.spec
    lines = [f"{spec.plan_date:%a %b %d} FOR {spec.pet_name}".upper()]

    task_lines = [_checklist_task_line(planned, spec.pet_name) for planned in response.scheduled]
    if len(task_lines) > CHECKLIST_MAX_TASK_LINES:
        # Keep the list short enough to read at a glance and say how many were cut.
        hidden_count = len(task_lines) - (CHECKLIST_MAX_TASK_LINES - 1)
        task_lines = task_lines[: CHECKLIST_MAX_TASK_LINES - 1] + [f"[ ] +{hidden_count} more in the full plan"]
    lines.extend(task_lines)

    # One fixed closing note, chosen by what matters most for this plan.
    has_medication = any("medication" in planned.tags for planned in response.scheduled)
    if not response.check_report.all_required_passed:
        note = "this plan has warnings, read the full plan."
    elif has_medication:
        note = "give medication exactly as your vet prescribed."
    elif response.left_out:
        note = "some care did not fit, see the full plan."
    else:
        note = "call your vet if anything seems off."
    lines.append(CHECKLIST_NOTE_PREFIX + note)
    return "\n".join(lines)


def check_checklist_rules(checklist_text: str) -> list[str]:
    """Return every checklist rule the text breaks. An empty list means it follows the style."""
    problems = []
    lines = checklist_text.split("\n")
    if not lines or not CHECKLIST_HEADER_PATTERN.match(lines[0]):
        problems.append("header is not an upper-case 'DAY MON DD FOR NAME' line")
    if not lines[-1].startswith(CHECKLIST_NOTE_PREFIX):
        problems.append('last line is not a "Note:"')

    task_lines = lines[1:-1]
    if len(task_lines) > CHECKLIST_MAX_TASK_LINES:
        problems.append(f"more than {CHECKLIST_MAX_TASK_LINES} task lines")
    for line in task_lines:
        if not (CHECKLIST_TASK_PATTERN.match(line) or CHECKLIST_OVERFLOW_PATTERN.match(line)):
            problems.append(f"task line is not in checklist form: {line!r}")
    for line in lines:
        if len(line) > CHECKLIST_MAX_LINE_LENGTH:
            problems.append(f"line longer than {CHECKLIST_MAX_LINE_LENGTH} characters: {line!r}")
    # Scores and guide ids belong in the full plan, not on the fridge.
    if re.search(r"\d\.\d|similarity|confidence|routine:|health:|situation:", checklist_text.lower()):
        problems.append("contains a score, similarity or guide id")
    return problems


def write_summary(response: AdvisorResponse, style: str = STANDARD_STYLE) -> str:
    """Write the summary in the requested style.

    A checklist that breaks its own rules is never shown; the standard
    summary is used instead.
    """
    if style == CHECKLIST_STYLE:
        checklist_text = write_checklist(response)
        if not check_checklist_rules(checklist_text):
            return checklist_text
    return write_standard_summary(response)


# --- Command line formatting ---------------------------------------------------


def format_table(headers: list[str], rows: list[list[str]]) -> str:
    """Draw a plain-text table with one line per row."""
    column_widths = [
        max(len(headers[column]), *(len(row[column]) for row in rows)) if rows else len(headers[column])
        for column in range(len(headers))
    ]

    def draw_line(cells: list[str]) -> str:
        return "| " + " | ".join(cell.ljust(width) for cell, width in zip(cells, column_widths)) + " |"

    border = "+" + "+".join("-" * (width + 2) for width in column_widths) + "+"
    header_border = border.replace("-", "=")
    return "\n".join([border, draw_line(headers), header_border, *(draw_line(row) for row in rows), border])


def _wrap(text: str, indent: str = "  ") -> str:
    """Wrap a paragraph to the output width with an indent."""
    # Guide ids such as "routine:dog-young" must not be split at their hyphen.
    return textwrap.fill(
        text, width=OUTPUT_WIDTH, initial_indent=indent, subsequent_indent=indent, break_on_hyphens=False
    )


def _format_request_reading(response: AdvisorResponse) -> list[str]:
    """Lines that show how each part of the request was understood."""
    parsed, spec = response.parsed, response.spec
    lines = ["How I read your request:"]
    lines.append(f"  - pet: {describe_pet(response)}  <- {parsed.evidence.get('pet', '')}; {parsed.evidence.get('age', '')}")
    assumed_care_time = {
        "household": "not stated, so I used the time saved in your household",
        "default": "not stated, so I assumed it",
    }
    care_time_evidence = parsed.evidence.get("care time") or assumed_care_time.get(spec.care_minutes_source, "")
    lines.append(f"  - care time: {spec.care_minutes} minutes  <- {care_time_evidence}")
    lines.append(f"  - day: {spec.plan_date:%a %b %d}  <- {parsed.evidence.get('day', '')}")
    if parsed.owner_away_window:
        lines.append(
            f"  - away: {parsed.owner_away_window[0]} to {parsed.owner_away_window[1]}  <- {parsed.evidence.get('away', '')}"
        )
    return lines


def _format_trace(response: AdvisorResponse, show_all_tool_calls: bool) -> list[str]:
    """Lines for the step-by-step trace, with the tool calls behind each step."""
    lines = ["Trace:"]
    for step_number, step in enumerate(response.trace, start=1):
        lines.append(textwrap.fill(
            f"{step_number}. {step.stage}: {step.detail}",
            width=OUTPUT_WIDTH, initial_indent="  ", subsequent_indent="     ", break_on_hyphens=False,
        ))
        if not step.tool_calls:
            continue
        # The first draft makes one add_task call per task, so it is summarized unless asked for in full.
        if step.stage == "ACT" and not show_all_tool_calls:
            tool_counts: dict[str, int] = {}
            for tool_call in step.tool_calls:
                tool_counts[tool_call.tool] = tool_counts.get(tool_call.tool, 0) + 1
            counted = ", ".join(f"{tool} x{count}" for tool, count in tool_counts.items())
            lines.append(f"       tools: {counted}")
        else:
            lines.extend(f"       tool: {tool_call}" for tool_call in step.tool_calls)
    return lines


def format_response(response: AdvisorResponse, show_trace: bool = False, show_all_tool_calls: bool = False) -> str:
    """Format a response for the command line."""
    lines = [f"Request: {response.request}"]

    # --- No plan: say why, and show the trace if it was asked for.
    if not response.has_plan:
        lines.append(f"Status: {response.status}")
        lines.append("")
        lines.append(textwrap.fill(response.message, width=OUTPUT_WIDTH))
        if show_trace and response.trace:
            lines.append("")
            lines.extend(_format_trace(response, show_all_tool_calls))
        return "\n".join(lines)

    spec, confidence = response.spec, response.confidence
    lines.append(
        f"Status: {response.status}   |   Confidence: {confidence.value:.2f} ({confidence.level})   |   "
        f"Style: {response.style}"
    )
    lines.append("")

    # --- The checklist style shows only the checklist and any warnings.
    if response.style == CHECKLIST_STYLE:
        lines.append(response.summary)
        for warning in response.warnings:
            lines.append(_wrap(f"Warning: {warning}", indent=""))
        if show_trace:
            lines.append("")
            lines.extend(_format_trace(response, show_all_tool_calls))
        return "\n".join(lines)

    # --- How the request was read, and which guides were used.
    lines.extend(_format_request_reading(response))
    lines.append("")
    lines.append("Guides used:")
    for source in spec.sources:
        matched = f"; matched: {', '.join(source.matched_terms)}" if source.matched_terms else ""
        lines.append(f"  - {source.doc_id}  \"{source.title}\"  (similarity {source.similarity:.2f}{matched})")
    if spec.changes:
        lines.append("What the guides changed:")
        lines.extend(f"  - {change}" for change in spec.changes)
    lines.append("")

    lines.append("Summary:")
    lines.append(_wrap(response.summary))
    lines.append("")

    # --- The schedule itself.
    rows = [
        [
            f"{planned.task.time}-{planned.task.end_time}",
            planned.task.pet_name,
            planned.task.description,
            str(planned.task.duration_minutes),
            planned.task.priority,
            planned.source_id,
        ]
        for planned in response.scheduled
    ]
    lines.append(format_table(["Time", "Pet", "Task", "Min", "Priority", "Source"], rows))
    lines.append(f"Care time used: {response.minutes_used} of {spec.care_minutes} minutes")

    changed_tasks = [(planned, change) for planned in response.scheduled for change in planned.history]
    if changed_tasks:
        lines.append("")
        lines.append("Changed from the first draft:")
        lines.extend(_wrap(f"- {planned.task.description}: {change}", indent="  ") for planned, change in changed_tasks)
    if response.left_out:
        lines.append("")
        lines.append("Left out:")
        lines.extend(
            _wrap(f"- {planned.preferred_time} {planned.task.description} ({planned.task.priority}): {reason}", indent="  ")
            for planned, reason in response.left_out
        )
    lines.append("")

    # --- Self-check result, warnings and advice.
    check_line = f"Self-check: {response.check_report.summary()}"
    if response.revision_count:
        check_line += f", after {response.revision_count} revision{'s' if response.revision_count != 1 else ''}"
    lines.append(check_line)
    for warning in response.warnings:
        lines.append(_wrap(f"Warning: {warning}", indent=""))
    for advice_text, source_id in response.advice:
        lines.append(_wrap(f"Advice: {advice_text} [{source_id}]", indent=""))

    if show_trace:
        lines.append("")
        lines.extend(_format_trace(response, show_all_tool_calls))
    return "\n".join(lines)
