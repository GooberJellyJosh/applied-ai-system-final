"""Tests for the command line app."""

import json

import pytest

from src import main as cli
from src.knowledge_base import ALL_SOURCES, KnowledgeBaseError
from tests.conftest import SAMPLE_HOUSEHOLD_PATH

FIXED_DATE = ["--date", "2026-12-01", "--no-log"]


def run(capsys, *arguments):
    """Helper: run the app and return (exit code, printed output, printed errors)."""
    exit_code = cli.main([*arguments, *FIXED_DATE])
    captured = capsys.readouterr()
    return exit_code, captured.out, captured.err


def test_ask_prints_a_plan(capsys):
    exit_code, output, _ = run(capsys, "--ask", "Plan today for my 3 year old dog. I have 3 hours.")
    assert exit_code == 0
    assert "Status: planned" in output
    assert "| Evening walk" in output


def test_trace_flag_adds_the_trace(capsys):
    _, output, _ = run(capsys, "--ask", "Plan today for my 3 year old dog. I have 3 hours.", "--trace")
    assert "1. GUARDRAIL: request accepted" in output
    assert "8. WRITE:" in output


def test_style_flag_switches_to_the_checklist(capsys):
    _, output, _ = run(capsys, "--ask", "Plan for Rex, my 3 year old dog. 3 hours.", "--style", "checklist")
    assert "TUE DEC 01 FOR REX" in output
    assert "[ ] 07:00 Morning walk (30 min)" in output


def test_household_flag_plans_around_saved_tasks(capsys):
    _, output, _ = run(capsys, "--ask", "Plan Mochi's day", "--household", str(SAMPLE_HOUSEHOLD_PATH))
    assert "Mochi is one of your saved pets" in output
    assert "| saved " in output


def test_sources_flag_limits_the_knowledge_base(capsys):
    request = "My 10 year old dog has arthritis. I have 2 hours."
    _, full_output, _ = run(capsys, "--ask", request)
    _, routine_only_output, _ = run(capsys, "--ask", request, "--sources", "routine")
    assert "health:arthritis" in full_output
    assert "health:arthritis" not in routine_only_output


def test_parse_sources():
    assert cli.parse_sources("all") == ALL_SOURCES
    assert cli.parse_sources("routine, Health") == ("routine", "health")


def test_bad_date_is_a_clear_error():
    with pytest.raises(KnowledgeBaseError, match="--date must look like"):
        cli.parse_today("next tuesday")


def test_unknown_source_exits_with_a_message_instead_of_a_stack_trace(capsys):
    exit_code, _, errors = run(capsys, "--ask", "plan for my cat", "--sources", "horoscope")
    assert exit_code == 1
    assert "Could not start: unknown source(s)" in errors


def test_missing_household_file_exits_with_a_message(capsys, tmp_path):
    exit_code, _, errors = run(capsys, "--ask", "plan for my cat", "--household", str(tmp_path / "missing.json"))
    assert exit_code == 1
    assert "household file not found" in errors


def test_save_flag_writes_the_new_tasks(capsys, tmp_path):
    household_copy = tmp_path / "household.json"
    household_copy.write_text(SAMPLE_HOUSEHOLD_PATH.read_text())
    _, output, _ = run(capsys, "--ask", "Plan Mochi's day", "--household", str(household_copy), "--save")
    assert "Saved 5 task(s) for Mochi" in output
    mochi = next(pet for pet in json.loads(household_copy.read_text())["pets"] if pet["name"] == "Mochi")
    assert len(mochi["tasks"]) == 7


def test_save_flag_does_nothing_for_a_refused_request(capsys, tmp_path):
    household_copy = tmp_path / "household.json"
    household_copy.write_text(SAMPLE_HOUSEHOLD_PATH.read_text())
    _, output, _ = run(capsys, "--ask", "my dog ate chocolate", "--household", str(household_copy), "--save")
    assert "Saved" not in output
    assert household_copy.read_text() == SAMPLE_HOUSEHOLD_PATH.read_text()


def test_chat_answers_until_quit_and_asks_before_saving(capsys, monkeypatch, tmp_path):
    household_copy = tmp_path / "household.json"
    household_copy.write_text(SAMPLE_HOUSEHOLD_PATH.read_text())
    typed_lines = iter(["Plan Mochi's day", "n", "what is the capital of France", "quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed_lines))
    exit_code, output, _ = run(capsys, "--chat", "--household", str(household_copy))
    assert exit_code == 0
    assert "Status: planned" in output
    assert "Not saved." in output
    assert "Status: off_topic" in output
    # The owner said no, so the household file is unchanged.
    assert household_copy.read_text() == SAMPLE_HOUSEHOLD_PATH.read_text()


def test_chat_saves_when_the_owner_says_yes(capsys, monkeypatch, tmp_path):
    household_copy = tmp_path / "household.json"
    household_copy.write_text(SAMPLE_HOUSEHOLD_PATH.read_text())
    typed_lines = iter(["Plan Mochi's day", "y", "quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed_lines))
    _, output, _ = run(capsys, "--chat", "--household", str(household_copy))
    assert "Saved 5 task(s) for Mochi" in output


def test_list_guides_shows_every_document(capsys):
    _, output, _ = run(capsys, "--list-guides")
    assert "routine:dog-young" in output
    assert "17 documents" in output


def test_demo_runs_the_original_pawpal_demo(capsys):
    exit_code = cli.main(["--demo"])
    assert exit_code == 0
    assert "Today's Schedule for Jordan" in capsys.readouterr().out


def test_no_arguments_prints_help(capsys):
    exit_code = cli.main([])
    assert exit_code == 0
    assert "usage:" in capsys.readouterr().out
