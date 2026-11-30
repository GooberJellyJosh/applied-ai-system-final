"""Tests for the standard summary, the checklist style, and the command line formatting."""

import pytest

from src.advisor import CareAdvisor
from src.response_writer import (
    CHECKLIST_MAX_LINE_LENGTH,
    CHECKLIST_MAX_TASK_LINES,
    CHECKLIST_STYLE,
    STANDARD_STYLE,
    check_checklist_rules,
    describe_pet,
    format_response,
    format_table,
    write_checklist,
    write_standard_summary,
    write_summary,
)
from tests.conftest import PLAN_DAY


@pytest.fixture(scope="module")
def advisor(guides_only_knowledge_base):
    return CareAdvisor(guides_only_knowledge_base)


@pytest.fixture(scope="module")
def household_advisor(knowledge_base):
    return CareAdvisor(knowledge_base)


def ask(advisor, request, style=STANDARD_STYLE):
    """Helper: answer a request on the fixed test day."""
    return advisor.answer(request, today=PLAN_DAY, style=style)


# --- Standard summary -----------------------------------------------------------


def test_standard_summary_names_the_pet_the_guide_and_the_time_used(advisor):
    response = ask(advisor, "Plan today for Rex, my 3 year old dog. I have 3 hours.")
    assert "Rex, a 3 year old adult dog" in response.summary
    assert '"Daily routine for an adult dog"' in response.summary
    assert "110 of your 180 minutes" in response.summary


def test_standard_summary_quotes_the_retrieved_guide(advisor, guides_only_knowledge_base):
    response = ask(advisor, "Plan today for my 3 year old dog. I have 3 hours.")
    guide_summary = guides_only_knowledge_base.get("routine:dog-adult").summary
    assert guide_summary in response.summary


def test_standard_summary_only_names_tasks_that_are_in_the_plan(advisor):
    response = ask(advisor, "Plan tomorrow for my 4 month old puppy. I have 90 minutes.")
    left_out_sentence = response.summary.split("Left out: ")[1]
    for planned, _ in response.left_out:
        assert planned.task.description in left_out_sentence


def test_standard_summary_mentions_revisions_and_unfixed_problems(advisor):
    revised = ask(advisor, "My 10 year old dog on a very hot day. I have 2 hours.")
    assert "I revised my first draft once: moved" in revised.summary
    partial = ask(advisor, "Plan for my 3 month old puppy, I work 9 to 5. I have 3 hours.")
    assert "a problem I could not fix" in partial.summary


@pytest.mark.parametrize(
    "request_text, expected_description",
    [
        ("Plan for Biscuit, my 4 month old puppy", "Biscuit, a 4 month old puppy"),
        ("Plan for Pixel, my 8 year old cat", "Pixel, an 8 year old adult cat"),
        ("Plan for my senior rabbit", "your senior rabbit"),
        ("Plan for my kitten", "your kitten"),
    ],
)
def test_pet_descriptions_read_naturally(advisor, request_text, expected_description):
    assert describe_pet(ask(advisor, request_text)) == expected_description


# --- Checklist style --------------------------------------------------------------


def test_checklist_follows_every_style_rule(advisor):
    response = ask(advisor, "Plan today for Rex, my 3 year old dog. I have 3 hours.", style=CHECKLIST_STYLE)
    assert check_checklist_rules(response.summary) == []
    lines = response.summary.split("\n")
    assert lines[0] == "TUE DEC 01 FOR REX"
    assert lines[1] == "[ ] 07:00 Morning walk (30 min)"
    assert lines[-1] == "Note: call your vet if anything seems off."
    assert len(lines) == len(response.scheduled) + 2


def test_checklist_has_no_scores_or_guide_ids(advisor):
    checklist = ask(advisor, "My 10 year old dog has arthritis. I have 2 hours.", style=CHECKLIST_STYLE).summary
    assert "routine:" not in checklist and "health:" not in checklist
    assert "confidence" not in checklist.lower()


def test_checklist_note_changes_with_the_plan(advisor):
    medication = ask(advisor, "My 5 year old diabetic cat. I have 2 hours.", style=CHECKLIST_STYLE)
    assert medication.summary.endswith("Note: give medication exactly as your vet prescribed.")
    left_out = ask(advisor, "Plan for my 4 month old puppy. I have 90 minutes.", style=CHECKLIST_STYLE)
    assert left_out.summary.endswith("Note: some care did not fit, see the full plan.")
    partial = ask(advisor, "Plan for my 3 month old puppy, I work 9 to 5. I have 3 hours.", style=CHECKLIST_STYLE)
    assert partial.summary.endswith("Note: this plan has warnings, read the full plan.")


def test_long_checklist_is_cut_to_the_line_limit(household_advisor):
    # A puppy routine on top of the household's saved tasks is more than sixteen tasks.
    response = ask(household_advisor, "Plan for Biscuit, my 4 month old puppy. I have 4 hours.", style=CHECKLIST_STYLE)
    assert len(response.scheduled) > CHECKLIST_MAX_TASK_LINES
    lines = response.summary.split("\n")
    assert len(lines) == CHECKLIST_MAX_TASK_LINES + 2
    hidden_count = len(response.scheduled) - (CHECKLIST_MAX_TASK_LINES - 1)
    assert lines[-2] == f"[ ] +{hidden_count} more in the full plan"
    assert check_checklist_rules(response.summary) == []


def test_checklist_says_whose_task_it_is_when_it_belongs_to_another_pet(household_advisor):
    checklist = ask(household_advisor, "Plan Luna's day. I have 3 hours.", style=CHECKLIST_STYLE).summary
    assert checklist.startswith("TUE DEC 01 FOR LUNA")
    assert "[ ] 07:30 Mochi: Morning walk (30 min)" in checklist
    assert "[ ] 07:15 Thyroid pill (5 min)" in checklist  # Luna's own task has no name in front
    assert check_checklist_rules(checklist) == []


def test_long_task_names_are_shortened_to_fit_the_line(advisor):
    response = ask(advisor, "My 10 year old dog has arthritis. I have 3 hours.")
    joint_check = next(planned for planned in response.scheduled if planned.need_id == "joint-care")
    joint_check.task.description = "Joint comfort check and a very long gentle massage for every leg"
    checklist = write_checklist(response)
    assert all(len(line) <= CHECKLIST_MAX_LINE_LENGTH for line in checklist.split("\n"))
    assert check_checklist_rules(checklist) == []


@pytest.mark.parametrize(
    "broken_checklist, expected_problem",
    [
        ("Today for Rex\n[ ] 07:00 Walk (30 min)\nNote: ok.", "header"),
        ("TUE DEC 01 FOR REX\n- 07:00 Walk (30 min)\nNote: ok.", "not in checklist form"),
        ("TUE DEC 01 FOR REX\n[ ] 07:00 Walk (30 min)", 'not a "Note:"'),
        ("TUE DEC 01 FOR REX\n[ ] 07:00 Walk (30 min)\nNote: confidence 0.92", "score"),
        ("TUE DEC 01 FOR REX\n[ ] 07:00 " + "Walk " * 15 + "(30 min)\nNote: ok.", "longer than"),
    ],
)
def test_rule_checker_catches_each_kind_of_violation(broken_checklist, expected_problem):
    problems = check_checklist_rules(broken_checklist)
    assert any(expected_problem in problem for problem in problems)


def test_checklist_that_breaks_the_rules_falls_back_to_the_standard_summary(advisor, monkeypatch):
    response = ask(advisor, "Plan today for Rex, my 3 year old dog. I have 3 hours.")
    monkeypatch.setattr("src.response_writer.write_checklist", lambda response: "not a checklist at all")
    assert write_summary(response, CHECKLIST_STYLE) == write_standard_summary(response)


# --- Command line formatting ---------------------------------------------------------


def test_table_columns_are_as_wide_as_their_longest_cell():
    table = format_table(["Time", "Task"], [["07:00", "Walk"], ["18:00", "A much longer task"]])
    lines = table.split("\n")
    assert len({len(line) for line in lines}) == 1  # every line is the same width
    assert lines[1].startswith("| Time  | Task")
    assert lines[2].startswith("+=")


def test_formatted_plan_shows_reading_guides_schedule_and_checks(advisor):
    output = format_response(ask(advisor, "My 10 year old dog Rex has arthritis. I have 2 hours."))
    assert "Status: planned" in output
    assert "How I read your request:" in output
    assert '<- you said "2 hours"' in output
    assert 'health:arthritis  "Arthritis and stiff joints"' in output
    assert "| Morning gentle walk" in output
    assert "Self-check: 9/9 checks passed" in output
    assert "Advice: Ask your vet about pain relief" in output
    assert "Trace:" not in output


def test_trace_is_shown_only_when_asked_for(household_advisor):
    response = ask(household_advisor, "Plan Mochi's day")
    compact = format_response(response, show_trace=True)
    assert "Trace:" in compact
    assert "tools: list_saved_tasks x1, add_task x5, build_daily_plan x1" in compact
    assert "tool: move_task('Dinner', from=18:00, to=17:50)" in compact
    full = format_response(response, show_trace=True, show_all_tool_calls=True)
    assert "tool: add_task('Evening walk', time=17:00" in full


def test_formatted_refusal_shows_the_message_and_no_schedule(advisor):
    output = format_response(ask(advisor, "my dog ate chocolate"))
    assert "Status: emergency" in output
    assert "veterinarian" in output
    assert "+---" not in output


def test_checklist_output_is_compact_but_keeps_warnings(advisor):
    response = ask(advisor, "plan for my dog", style=CHECKLIST_STYLE)
    output = format_response(response)
    assert "FOR YOUR DOG" in output
    assert "Warning: You did not give an age" in output
    assert "How I read your request" not in output
