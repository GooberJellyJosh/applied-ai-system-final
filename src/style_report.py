"""Style report: measures how the checklist style differs from the standard style.

The checklist is a specialized output style with fixed rules. This script
writes every plan in the evaluation set both ways and measures the difference,
so the claim "the checklist style behaves differently" is backed by numbers.

    python -m src.style_report
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass

from src.advisor import CareAdvisor
from src.evaluate import SAMPLE_HOUSEHOLD_PATH, load_cases
from src.knowledge_base import KnowledgeBaseError, load_knowledge_base
from src.response_writer import (
    CHECKLIST_HEADER_PATTERN,
    CHECKLIST_RULES,
    CHECKLIST_STYLE,
    STANDARD_STYLE,
    check_checklist_rules,
)

TICK_BOX_PREFIX = "[ ] "
SENTENCE_END_PATTERN = re.compile(r"[.!?](?:\s|$)")


@dataclass
class StyleMeasurements:
    """Averages for one style over every plan in the evaluation set."""

    style: str
    summaries: int
    average_words: float
    average_lines: float
    longest_line: int
    starts_with_header_percent: float
    tick_box_lines_percent: float
    average_sentences: float
    follows_every_rule_percent: float


def _percent(count: int, total: int) -> float:
    """Share as a percentage, or 0 when there is nothing to count."""
    return 100 * count / total if total else 0.0


def measure_style(style: str, summaries: list[str]) -> StyleMeasurements:
    """Measure a list of summaries written in one style."""
    total = len(summaries)
    all_lines = [line for summary in summaries for line in summary.split("\n")]
    # The header and the closing note are not task lines.
    task_lines = [line for summary in summaries for line in summary.split("\n")[1:-1]]
    return StyleMeasurements(
        style=style,
        summaries=total,
        average_words=sum(len(summary.split()) for summary in summaries) / total if total else 0.0,
        average_lines=len(all_lines) / total if total else 0.0,
        longest_line=max((len(line) for line in all_lines), default=0),
        starts_with_header_percent=_percent(
            sum(1 for summary in summaries if CHECKLIST_HEADER_PATTERN.match(summary.split("\n")[0])), total
        ),
        tick_box_lines_percent=_percent(
            sum(1 for line in task_lines if line.startswith(TICK_BOX_PREFIX)), len(task_lines)
        ),
        average_sentences=sum(len(SENTENCE_END_PATTERN.findall(summary)) for summary in summaries) / total
        if total
        else 0.0,
        follows_every_rule_percent=_percent(
            sum(1 for summary in summaries if not check_checklist_rules(summary)), total
        ),
    )


def collect_summaries() -> dict[str, list[str]]:
    """Write every evaluation request that gets a plan in both styles."""
    cases, plan_date = load_cases()
    advisor_without_household = CareAdvisor(load_knowledge_base())
    advisor_with_household = CareAdvisor(load_knowledge_base(household_path=SAMPLE_HOUSEHOLD_PATH))

    summaries: dict[str, list[str]] = {STANDARD_STYLE: [], CHECKLIST_STYLE: []}
    for case in cases:
        advisor = advisor_with_household if case.get("use_household") else advisor_without_household
        for style in (STANDARD_STYLE, CHECKLIST_STYLE):
            response = advisor.answer(case["request"], today=plan_date, style=style)
            if response.has_plan:
                summaries[style].append(response.summary)
    return summaries


def format_report(standard: StyleMeasurements, checklist: StyleMeasurements) -> str:
    """Build the comparison table."""
    rows = [
        ("Summaries measured", f"{standard.summaries}", f"{checklist.summaries}"),
        ("Average words", f"{standard.average_words:.1f}", f"{checklist.average_words:.1f}"),
        ("Average lines", f"{standard.average_lines:.1f}", f"{checklist.average_lines:.1f}"),
        ("Longest line (characters)", f"{standard.longest_line}", f"{checklist.longest_line}"),
        ("Starts with the upper-case header", f"{standard.starts_with_header_percent:.0f}%", f"{checklist.starts_with_header_percent:.0f}%"),
        ("Task lines that are tick boxes", f"{standard.tick_box_lines_percent:.0f}%", f"{checklist.tick_box_lines_percent:.0f}%"),
        ("Average full sentences", f"{standard.average_sentences:.1f}", f"{checklist.average_sentences:.1f}"),
        ("Follows every checklist rule", f"{standard.follows_every_rule_percent:.0f}%", f"{checklist.follows_every_rule_percent:.0f}%"),
    ]
    lines = ["PawPal+ style report: standard summary vs. checklist style", "", "Checklist rules:"]
    lines.extend(f"  {number}. {rule}" for number, rule in enumerate(CHECKLIST_RULES, start=1))
    lines.extend(["", f"{'Measure':<36} {'Standard':>10} {'Checklist':>10}", "-" * 58])
    lines.extend(f"{measure:<36} {standard_value:>10} {checklist_value:>10}" for measure, standard_value, checklist_value in rows)
    return "\n".join(lines)


def main() -> int:
    """Print the style report."""
    try:
        summaries = collect_summaries()
    except KnowledgeBaseError as error:
        print(f"Could not build the style report: {error}", file=sys.stderr)
        return 1
    standard = measure_style(STANDARD_STYLE, summaries[STANDARD_STYLE])
    checklist = measure_style(CHECKLIST_STYLE, summaries[CHECKLIST_STYLE])
    print(format_report(standard, checklist))

    # Show one request written both ways so the difference can be seen as well as measured.
    print("\nSame plan, both styles\n")
    print("Standard:")
    print(f"  {summaries[STANDARD_STYLE][0]}")
    print("\nChecklist:")
    print("\n".join(f"  {line}" for line in summaries[CHECKLIST_STYLE][0].split("\n")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
