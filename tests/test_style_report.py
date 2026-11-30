"""Tests for the report that compares the checklist style with the standard style."""

from src.response_writer import CHECKLIST_MAX_LINE_LENGTH, CHECKLIST_STYLE, STANDARD_STYLE
from src.style_report import collect_summaries, format_report, main, measure_style

STANDARD_EXAMPLE = "I planned Tue Dec 01 for Rex. The plan has 2 tasks and uses 40 of your 60 minutes."
CHECKLIST_EXAMPLE = "TUE DEC 01 FOR REX\n[ ] 07:00 Morning walk (30 min)\n[ ] 07:30 Breakfast (10 min)\nNote: call your vet if anything seems off."


def test_measurements_for_one_checklist():
    measurements = measure_style(CHECKLIST_STYLE, [CHECKLIST_EXAMPLE])
    assert measurements.summaries == 1
    assert measurements.average_lines == 4
    assert measurements.average_sentences == 1  # only the closing note is a sentence
    assert measurements.starts_with_header_percent == 100
    assert measurements.tick_box_lines_percent == 100
    assert measurements.follows_every_rule_percent == 100


def test_measurements_for_one_standard_summary():
    measurements = measure_style(STANDARD_STYLE, [STANDARD_EXAMPLE])
    assert measurements.average_lines == 1
    assert measurements.average_sentences == 2
    assert measurements.starts_with_header_percent == 0
    assert measurements.follows_every_rule_percent == 0


def test_empty_input_does_not_divide_by_zero():
    measurements = measure_style(STANDARD_STYLE, [])
    assert measurements.summaries == 0
    assert measurements.average_words == 0
    assert measurements.follows_every_rule_percent == 0


def test_every_planned_request_is_written_in_both_styles():
    summaries = collect_summaries()
    assert len(summaries[STANDARD_STYLE]) == len(summaries[CHECKLIST_STYLE]) >= 25


def test_checklist_style_measurably_differs_from_the_standard_style():
    summaries = collect_summaries()
    standard = measure_style(STANDARD_STYLE, summaries[STANDARD_STYLE])
    checklist = measure_style(CHECKLIST_STYLE, summaries[CHECKLIST_STYLE])
    # The checklist always follows its rules; the standard summary never does.
    assert checklist.follows_every_rule_percent == 100
    assert standard.follows_every_rule_percent == 0
    assert checklist.longest_line <= CHECKLIST_MAX_LINE_LENGTH < standard.longest_line
    assert checklist.average_sentences < standard.average_sentences
    assert checklist.average_lines > standard.average_lines


def test_report_shows_both_columns_and_the_rules():
    standard = measure_style(STANDARD_STYLE, [STANDARD_EXAMPLE])
    checklist = measure_style(CHECKLIST_STYLE, [CHECKLIST_EXAMPLE])
    report = format_report(standard, checklist)
    assert "Standard  Checklist" in report
    assert "Follows every checklist rule" in report
    assert "1. the first line is an upper-case header" in report


def test_command_prints_the_report_and_an_example(capsys):
    assert main() == 0
    output = capsys.readouterr().out
    assert "PawPal+ style report" in output
    assert "Same plan, both styles" in output
    assert "[ ] 07:00 Morning walk (30 min)" in output
