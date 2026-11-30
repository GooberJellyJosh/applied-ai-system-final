"""Evaluation harness for the care advisor.

Runs the advisor on the fixed requests in data/evaluation_cases.json, checks
each answer against what the case expects, and prints a pass/fail report with
confidence scores. Each request is answered twice to check that the system is
consistent, and --baseline repeats the whole set with the routine guides only
to show what the other knowledge sources add.

    python -m src.evaluate
    python -m src.evaluate --baseline
    python -m src.evaluate --baseline --json assets/sample_runs/evaluation_results.json
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from src.advisor import AdvisorResponse, CareAdvisor
from src.knowledge_base import ALL_SOURCES, PROJECT_ROOT, ROUTINE, KnowledgeBaseError, load_knowledge_base
from src.scheduler_tools import to_minutes

DEFAULT_CASES_PATH = PROJECT_ROOT / "data" / "evaluation_cases.json"
SAMPLE_HOUSEHOLD_PATH = PROJECT_ROOT / "data" / "sample_household.json"

# The simpler system the full advisor is compared with.
BASELINE_SOURCES = (ROUTINE,)


@dataclass
class CaseResult:
    """How the advisor did on one evaluation case."""

    case_id: str
    category: str
    request: str
    passed: bool
    status: str
    confidence: float | None
    revision_count: int
    consistent: bool  # True when a second run gave the same answer
    failures: list[str] = field(default_factory=list)


def _scheduled_descriptions(response: AdvisorResponse) -> list[str]:
    """Lower-cased names of the scheduled tasks."""
    return [planned.task.description.lower() for planned in response.scheduled]


def _tasks_matching(response: AdvisorResponse, text: str) -> list:
    """Scheduled tasks whose name contains the text, ignoring case."""
    return [planned for planned in response.scheduled if text.lower() in planned.task.description.lower()]


def check_expectations(expect: dict, response: AdvisorResponse) -> list[str]:
    """Compare a response with a case's expectations and return every mismatch."""
    failures: list[str] = []

    if response.status != expect["status"]:
        failures.append(f"status was '{response.status}', expected '{expect['status']}'")

    # --- Expectations about a refusal message.
    for wanted_text in expect.get("message_contains", []):
        if wanted_text.lower() not in response.message.lower():
            failures.append(f"message does not mention '{wanted_text}'")

    # The remaining expectations describe a plan, so they need one to exist.
    if not response.has_plan:
        plan_keys = set(expect) - {"status", "message_contains"}
        if plan_keys:
            failures.append(f"no plan was made, so these could not be checked: {', '.join(sorted(plan_keys))}")
        return failures

    spec = response.spec
    descriptions = _scheduled_descriptions(response)

    # --- How the request was understood.
    if "species" in expect and spec.species != expect["species"]:
        failures.append(f"species was '{spec.species}', expected '{expect['species']}'")
    if "life_stage" in expect and spec.life_stage != expect["life_stage"]:
        failures.append(f"life stage was '{spec.life_stage}', expected '{expect['life_stage']}'")

    # --- Which guides were retrieved and used.
    for source_id in expect.get("sources_used", []):
        if source_id not in spec.source_ids():
            failures.append(f"guide '{source_id}' was not used")
    for source_id in expect.get("sources_not_used", []):
        if source_id in spec.source_ids():
            failures.append(f"guide '{source_id}' was used but should not have been")

    # --- What is in the schedule.
    for wanted_task in expect.get("includes", []):
        if not any(wanted_task.lower() in description for description in descriptions):
            failures.append(f"schedule has no '{wanted_task}'")
    for unwanted_task in expect.get("excludes", []):
        if any(unwanted_task.lower() in description for description in descriptions):
            failures.append(f"schedule should not have '{unwanted_task}'")
    for task_text, minimum_count in expect.get("min_count", {}).items():
        actual_count = len(_tasks_matching(response, task_text))
        if actual_count < minimum_count:
            failures.append(f"'{task_text}' appears {actual_count} time(s), expected at least {minimum_count}")
    for task_text, maximum_count in expect.get("max_count", {}).items():
        actual_count = len(_tasks_matching(response, task_text))
        if actual_count > maximum_count:
            failures.append(f"'{task_text}' appears {actual_count} time(s), expected at most {maximum_count}")

    # --- How long tasks are and when they happen.
    for task_text, maximum_minutes in expect.get("max_minutes", {}).items():
        for planned in _tasks_matching(response, task_text):
            if planned.task.duration_minutes > maximum_minutes:
                failures.append(
                    f"'{planned.task.description}' is {planned.task.duration_minutes} min, expected at most {maximum_minutes}"
                )
    for task_name, wanted_minutes in expect.get("task_minutes", {}).items():
        matching = [planned for planned in response.scheduled if planned.task.description == task_name]
        if not matching or matching[0].task.duration_minutes != wanted_minutes:
            actual = matching[0].task.duration_minutes if matching else "missing"
            failures.append(f"'{task_name}' is {actual} min, expected {wanted_minutes}")
    for task_name, wanted_time in expect.get("task_times", {}).items():
        matching = [planned for planned in response.scheduled if planned.task.description == task_name]
        if not matching or matching[0].task.time != wanted_time:
            actual = matching[0].task.time if matching else "missing"
            failures.append(f"'{task_name}' is at {actual}, expected {wanted_time}")
    if "no_task_between" in expect:
        window = expect["no_task_between"]
        window_start, window_end = to_minutes(window["start"]), to_minutes(window["end"])
        for planned in _tasks_matching(response, window.get("match", "")):
            # Saved tasks are the owner's own choice and are not judged here.
            inside_window = planned.task.start_minutes < window_end and planned.task.end_minutes > window_start
            if inside_window and not planned.is_saved:
                failures.append(f"'{planned.label}' is between {window['start']} and {window['end']}")
    if "max_total_minutes" in expect and response.minutes_used > expect["max_total_minutes"]:
        failures.append(f"plan uses {response.minutes_used} min, expected at most {expect['max_total_minutes']}")

    # --- No two tasks may overlap unless both were saved that way by the owner.
    ordered = sorted(response.scheduled, key=lambda planned: planned.task.start_minutes)
    for earlier, later in zip(ordered, ordered[1:]):
        if later.task.start_minutes < earlier.task.end_minutes and not (earlier.is_saved and later.is_saved):
            failures.append(f"'{earlier.label}' overlaps '{later.label}'")

    # --- The agent's behavior and its confidence.
    if response.revision_count < expect.get("min_revisions", 0):
        failures.append(f"{response.revision_count} revision(s), expected at least {expect['min_revisions']}")
    confidence = response.confidence.value
    if "confidence_at_least" in expect and confidence < expect["confidence_at_least"]:
        failures.append(f"confidence {confidence:.2f} is below {expect['confidence_at_least']}")
    if "confidence_at_most" in expect and confidence > expect["confidence_at_most"]:
        failures.append(f"confidence {confidence:.2f} is above {expect['confidence_at_most']}")

    # --- What the owner is told.
    all_warnings = " ".join(response.warnings).lower()
    for wanted_text in expect.get("warning_contains", []):
        if wanted_text.lower() not in all_warnings:
            failures.append(f"no warning mentions '{wanted_text}'")
    all_advice = " ".join(advice_text for advice_text, _ in response.advice).lower()
    for wanted_text in expect.get("advice_contains", []):
        if wanted_text.lower() not in all_advice:
            failures.append(f"no advice mentions '{wanted_text}'")

    return failures


def response_signature(response: AdvisorResponse) -> tuple:
    """Everything that should be identical when the same request is answered twice."""
    schedule = tuple(
        (planned.task.time, planned.task.description, planned.task.duration_minutes) for planned in response.scheduled
    )
    confidence = response.confidence.value if response.confidence else None
    return response.status, schedule, confidence, response.message


def load_cases(cases_path: str | Path = DEFAULT_CASES_PATH) -> tuple[list[dict], date]:
    """Read the evaluation cases and the fixed plan date they use."""
    try:
        raw_file = json.loads(Path(cases_path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise KnowledgeBaseError(f"evaluation cases not found: {cases_path}") from None
    except json.JSONDecodeError as error:
        raise KnowledgeBaseError(f"evaluation cases are not valid JSON: {error}") from None
    return raw_file["cases"], date.fromisoformat(raw_file["plan_date"])


def run_evaluation(cases: list[dict], plan_date: date, sources: tuple[str, ...] = ALL_SOURCES) -> list[CaseResult]:
    """Run every case and return one result per case."""
    # Two advisors: one that knows the sample household and one that does not.
    advisor_without_household = CareAdvisor(load_knowledge_base(sources=sources))
    advisor_with_household = CareAdvisor(load_knowledge_base(household_path=SAMPLE_HOUSEHOLD_PATH, sources=sources))

    results = []
    for case in cases:
        advisor = advisor_with_household if case.get("use_household") else advisor_without_household
        first_response = advisor.answer(case["request"], today=plan_date)
        second_response = advisor.answer(case["request"], today=plan_date)
        failures = check_expectations(case["expect"], first_response)
        results.append(
            CaseResult(
                case_id=case["id"],
                category=case["category"],
                request=case["request"],
                passed=not failures,
                status=first_response.status,
                confidence=first_response.confidence.value if first_response.confidence else None,
                revision_count=first_response.revision_count,
                consistent=response_signature(first_response) == response_signature(second_response),
                failures=failures,
            )
        )
    return results


def _average(values: list[float]) -> float | None:
    """Mean of a list, or None when the list is empty."""
    return sum(values) / len(values) if values else None


def summarize(results: list[CaseResult]) -> dict:
    """Work out the totals shown at the bottom of the report."""
    by_category: dict[str, list[int]] = {}
    for result in results:
        passed_and_total = by_category.setdefault(result.category, [0, 0])
        passed_and_total[0] += int(result.passed)
        passed_and_total[1] += 1
    confidences_when_passed = [result.confidence for result in results if result.passed and result.confidence is not None]
    confidences_when_failed = [result.confidence for result in results if not result.passed and result.confidence is not None]
    return {
        "total": len(results),
        "passed": sum(1 for result in results if result.passed),
        "consistent": sum(1 for result in results if result.consistent),
        "by_category": {category: tuple(counts) for category, counts in by_category.items()},
        "average_confidence_all_plans": _average(confidences_when_passed + confidences_when_failed),
        "average_confidence_passed": _average(confidences_when_passed),
        "average_confidence_failed": _average(confidences_when_failed),
    }


def _format_confidence(confidence: float | None) -> str:
    """Show a confidence as two decimals, or a dash when there was no plan."""
    return f"{confidence:.2f}" if confidence is not None else "  - "


def format_report(results: list[CaseResult], sources: tuple[str, ...], baseline: list[CaseResult] | None = None) -> str:
    """Build the text report."""
    summary = summarize(results)
    lines = [
        "PawPal+ Care Advisor evaluation",
        f"Knowledge sources: {', '.join(sources)}   |   Cases: {summary['total']}",
        "",
        f"{'#':>2}  {'Case':<34} {'Category':<11} {'Result':<6} {'Status':<11} {'Conf':<5} {'Rev':<3} Same twice",
        "-" * 88,
    ]
    for number, result in enumerate(results, start=1):
        lines.append(
            f"{number:>2}  {result.case_id:<34} {result.category:<11} {'PASS' if result.passed else 'FAIL':<6} "
            f"{result.status:<11} {_format_confidence(result.confidence):<5} {result.revision_count:<3} "
            f"{'yes' if result.consistent else 'NO'}"
        )

    failed_results = [result for result in results if not result.passed]
    if failed_results:
        lines.extend(["", "Failed cases"])
        for result in failed_results:
            lines.append(f"  {result.case_id}: \"{result.request}\"")
            lines.extend(f"      - {failure}" for failure in result.failures)

    percent_passed = 100 * summary["passed"] / summary["total"] if summary["total"] else 0
    lines.extend(["", "Summary", f"  Passed: {summary['passed']} of {summary['total']} ({percent_passed:.0f}%)"])
    category_text = ", ".join(
        f"{category} {passed}/{total}" for category, (passed, total) in summary["by_category"].items()
    )
    lines.append(f"  By category: {category_text}")
    lines.append(f"  Consistency: {summary['consistent']} of {summary['total']} cases gave the same answer twice")
    lines.append(
        "  Average confidence: "
        f"{_format_confidence(summary['average_confidence_all_plans'])} over all plans, "
        f"{_format_confidence(summary['average_confidence_passed'])} on passed cases, "
        f"{_format_confidence(summary['average_confidence_failed'])} on failed cases"
    )

    if baseline is not None:
        baseline_summary = summarize(baseline)
        lines.append(
            f"  Baseline (routine guides only): {baseline_summary['passed']} of {baseline_summary['total']} cases"
        )
        # Show exactly which cases the extra knowledge sources are responsible for.
        baseline_passed_ids = {result.case_id for result in baseline if result.passed}
        gained = [result.case_id for result in results if result.passed and result.case_id not in baseline_passed_ids]
        lost = [result.case_id for result in results if not result.passed and result.case_id in baseline_passed_ids]
        lines.append(f"  Passed only with the full knowledge base ({len(gained)}): {', '.join(gained) or 'none'}")
        lines.append(f"  Passed only by the baseline ({len(lost)}): {', '.join(lost) or 'none'}")
    return "\n".join(lines)


def results_as_json(results: list[CaseResult], baseline: list[CaseResult] | None) -> dict:
    """Package the results for a JSON file."""
    package = {"summary": summarize(results), "cases": [vars(result) for result in results]}
    if baseline is not None:
        package["baseline_summary"] = summarize(baseline)
        package["baseline_cases"] = [vars(result) for result in baseline]
    return package


def main(argument_list: list[str] | None = None) -> int:
    """Run the evaluation from the command line."""
    parser = argparse.ArgumentParser(prog="python -m src.evaluate", description="Evaluate the PawPal+ care advisor.")
    parser.add_argument("--cases", default=str(DEFAULT_CASES_PATH), help="path to the evaluation cases file")
    parser.add_argument("--baseline", action="store_true", help="also run with the routine guides only")
    parser.add_argument("--json", metavar="FILE", help="also write the results to a JSON file")
    parser.add_argument("--strict", action="store_true", help="exit with code 1 if any case fails")
    arguments = parser.parse_args(argument_list)

    try:
        cases, plan_date = load_cases(arguments.cases)
        results = run_evaluation(cases, plan_date)
        baseline = run_evaluation(cases, plan_date, sources=BASELINE_SOURCES) if arguments.baseline else None
    except KnowledgeBaseError as error:
        print(f"Could not run the evaluation: {error}", file=sys.stderr)
        return 1

    print(format_report(results, ALL_SOURCES, baseline))
    if arguments.json:
        json_path = Path(arguments.json)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(results_as_json(results, baseline), indent=2) + "\n", encoding="utf-8")
        print(f"\nResults written to {json_path}")

    any_failed = any(not result.passed for result in results)
    return 1 if arguments.strict and any_failed else 0


if __name__ == "__main__":
    sys.exit(main())
