"""Tests for the evaluation harness."""

import json

import pytest

from src import evaluate
from src.advisor import CareAdvisor
from src.evaluate import (
    BASELINE_SOURCES,
    check_expectations,
    format_report,
    load_cases,
    response_signature,
    run_evaluation,
    summarize,
)
from src.knowledge_base import KnowledgeBaseError
from tests.conftest import PLAN_DAY

# A small set of cases so the harness itself can be tested quickly.
SMALL_CASES = [
    {
        "id": "arthritis",
        "category": "health",
        "request": "My 6 year old dog has arthritis. I have 3 hours.",
        "expect": {"status": "planned", "sources_used": ["health:arthritis"], "max_minutes": {"walk": 15}},
    },
    {
        "id": "emergency",
        "category": "guardrail",
        "request": "my dog ate chocolate",
        "expect": {"status": "emergency", "message_contains": ["veterinarian"]},
    },
    {
        "id": "expects-the-impossible",
        "category": "known-hard",
        "request": "Plan for my 3 year old dog. I have 3 hours.",
        "expect": {"status": "planned", "includes": ["Scoop litter box"]},
    },
]


@pytest.fixture(scope="module")
def advisor(guides_only_knowledge_base):
    return CareAdvisor(guides_only_knowledge_base)


def answer(advisor, request):
    return advisor.answer(request, today=PLAN_DAY)


def test_matching_response_has_no_failures(advisor):
    response = answer(advisor, "My 6 year old dog has arthritis. I have 3 hours.")
    expectations = {
        "status": "planned",
        "species": "dog",
        "life_stage": "adult",
        "sources_used": ["health:arthritis"],
        "sources_not_used": ["situation:hot-weather"],
        "includes": ["Joint comfort check"],
        "excludes": ["Cool water"],
        "min_count": {"walk": 2},
        "max_count": {"walk": 2},
        "max_minutes": {"walk": 15},
        "task_minutes": {"Morning walk": 15},
        "task_times": {"Morning walk": "07:00"},
        "no_task_between": {"start": "22:00", "end": "23:59"},
        "max_total_minutes": 180,
        "confidence_at_least": 0.75,
        "advice_contains": ["pain relief"],
    }
    assert check_expectations(expectations, response) == []


@pytest.mark.parametrize(
    "expectation, expected_failure",
    [
        ({"status": "partial"}, "status was 'planned'"),
        ({"species": "cat"}, "species was 'dog'"),
        ({"life_stage": "senior"}, "life stage was 'adult'"),
        ({"sources_used": ["health:diabetes"]}, "'health:diabetes' was not used"),
        ({"sources_not_used": ["health:arthritis"]}, "should not have been"),
        ({"includes": ["Insulin"]}, "no 'Insulin'"),
        ({"excludes": ["Dinner"]}, "should not have 'Dinner'"),
        ({"min_count": {"walk": 3}}, "expected at least 3"),
        ({"max_count": {"walk": 1}}, "expected at most 1"),
        ({"max_minutes": {"walk": 10}}, "expected at most 10"),
        ({"task_minutes": {"Morning walk": 30}}, "expected 30"),
        ({"task_times": {"Morning walk": "09:00"}}, "expected 09:00"),
        ({"task_times": {"Bath": "09:00"}}, "is at missing"),
        ({"no_task_between": {"match": "walk", "start": "06:00", "end": "08:00"}}, "is between 06:00 and 08:00"),
        ({"max_total_minutes": 10}, "expected at most 10"),
        ({"min_revisions": 2}, "expected at least 2"),
        ({"confidence_at_least": 1.5}, "is below"),  # higher than any score can be
        ({"confidence_at_most": 0.2}, "is above"),
        ({"warning_contains": ["midday visit"]}, "no warning mentions"),
        ({"advice_contains": ["insulin"]}, "no advice mentions"),
    ],
)
def test_each_expectation_reports_a_mismatch(advisor, expectation, expected_failure):
    response = answer(advisor, "My 6 year old dog has arthritis. I have 3 hours.")
    failures = check_expectations({"status": "planned", **expectation}, response)
    assert any(expected_failure in failure for failure in failures), failures


def test_plan_expectations_fail_clearly_when_there_is_no_plan(advisor):
    response = answer(advisor, "my dog ate chocolate")
    failures = check_expectations({"status": "planned", "includes": ["Dinner"]}, response)
    assert any("status was 'emergency'" in failure for failure in failures)
    assert any("no plan was made" in failure for failure in failures)


def test_refusal_message_is_checked(advisor):
    response = answer(advisor, "plan my hamster's day")
    assert check_expectations({"status": "unsupported", "message_contains": ["hamster"]}, response) == []
    failures = check_expectations({"status": "unsupported", "message_contains": ["parrot"]}, response)
    assert failures == ["message does not mention 'parrot'"]


def test_signature_is_the_same_for_the_same_request(advisor):
    first = answer(advisor, "Plan for my 4 month old puppy. I have 90 minutes.")
    second = answer(advisor, "Plan for my 4 month old puppy. I have 90 minutes.")
    different = answer(advisor, "Plan for my 4 month old puppy. I have 3 hours.")
    assert response_signature(first) == response_signature(second)
    assert response_signature(first) != response_signature(different)


def test_run_evaluation_scores_each_case():
    results = run_evaluation(SMALL_CASES, PLAN_DAY)
    assert [result.passed for result in results] == [True, True, False]
    assert all(result.consistent for result in results)
    assert results[1].confidence is None  # a refusal has no confidence score
    assert results[2].failures == ["schedule has no 'Scoop litter box'"]


def test_baseline_loses_the_case_that_needs_a_health_note():
    full_results = run_evaluation(SMALL_CASES, PLAN_DAY)
    baseline_results = run_evaluation(SMALL_CASES, PLAN_DAY, sources=BASELINE_SOURCES)
    assert full_results[0].passed
    assert not baseline_results[0].passed
    assert baseline_results[1].passed  # guardrails do not depend on the knowledge sources


def test_summary_counts_by_category_and_averages_confidence():
    summary = summarize(run_evaluation(SMALL_CASES, PLAN_DAY))
    assert (summary["passed"], summary["total"], summary["consistent"]) == (2, 3, 3)
    assert summary["by_category"] == {"health": (1, 1), "guardrail": (1, 1), "known-hard": (0, 1)}
    assert 0 < summary["average_confidence_passed"] <= 1
    assert 0 < summary["average_confidence_failed"] <= 1


def test_report_lists_results_failures_and_the_baseline():
    results = run_evaluation(SMALL_CASES, PLAN_DAY)
    baseline = run_evaluation(SMALL_CASES, PLAN_DAY, sources=BASELINE_SOURCES)
    report = format_report(results, ("routine", "health"), baseline)
    assert "Passed: 2 of 3 (67%)" in report
    assert "expects-the-impossible" in report and "FAIL" in report
    assert "schedule has no 'Scoop litter box'" in report
    assert "Baseline (routine guides only): 1 of 3 cases" in report
    assert "Passed only with the full knowledge base (1): arthritis" in report


def test_the_real_case_file_is_well_formed():
    cases, plan_date = load_cases()
    assert len(cases) >= 30
    assert plan_date == PLAN_DAY
    case_ids = [case["id"] for case in cases]
    assert len(case_ids) == len(set(case_ids))
    for case in cases:
        assert {"id", "category", "request", "expect"} <= set(case)
        assert "status" in case["expect"]


def test_missing_case_file_is_a_clear_error(tmp_path):
    with pytest.raises(KnowledgeBaseError, match="evaluation cases not found"):
        load_cases(tmp_path / "missing.json")


def test_command_line_prints_the_report_and_writes_json(capsys, tmp_path):
    cases_file = tmp_path / "cases.json"
    cases_file.write_text(json.dumps({"plan_date": "2026-12-01", "cases": SMALL_CASES}))
    json_file = tmp_path / "out" / "results.json"

    exit_code = evaluate.main(["--cases", str(cases_file), "--baseline", "--json", str(json_file)])
    assert exit_code == 0
    assert "Passed: 2 of 3" in capsys.readouterr().out
    saved = json.loads(json_file.read_text())
    assert saved["summary"]["passed"] == 2
    assert saved["baseline_summary"]["passed"] == 1
    assert len(saved["cases"]) == 3


def test_strict_mode_fails_the_run_when_a_case_fails(capsys, tmp_path):
    cases_file = tmp_path / "cases.json"
    cases_file.write_text(json.dumps({"plan_date": "2026-12-01", "cases": SMALL_CASES}))
    assert evaluate.main(["--cases", str(cases_file), "--strict"]) == 1
    cases_file.write_text(json.dumps({"plan_date": "2026-12-01", "cases": SMALL_CASES[:2]}))
    assert evaluate.main(["--cases", str(cases_file), "--strict"]) == 0
    capsys.readouterr()
