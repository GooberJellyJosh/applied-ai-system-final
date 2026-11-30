"""Command line entry point for PawPal+.

Examples:
    python -m src.main --ask "Plan today for my 3 year old dog. I have 90 minutes."
    python -m src.main --ask "Plan Luna's day" --household data/sample_household.json --trace
    python -m src.main --ask "my senior cat" --style checklist
    python -m src.main --chat
    python -m src.main --demo            (the original PawPal+ scheduling demo)
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from src.advisor import AdvisorResponse, CareAdvisor, save_plan_to_household
from src.app_logging import DEFAULT_LOG_PATH, configure_file_logging
from src.knowledge_base import ALL_SOURCES, PROJECT_ROOT, KnowledgeBaseError, load_knowledge_base
from src.response_writer import STANDARD_STYLE, STYLES, format_response

# The file the web app saves the owner's pets and tasks to.
DEFAULT_HOUSEHOLD_PATH = PROJECT_ROOT / "data.json"

CHAT_EXIT_WORDS = {"quit", "exit", "q"}


def build_argument_parser() -> argparse.ArgumentParser:
    """Describe the command line options."""
    parser = argparse.ArgumentParser(
        prog="python -m src.main",
        description="PawPal+ care advisor: plans a pet's day from a plain-English request.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ask", metavar="REQUEST", help="answer one request and exit")
    mode.add_argument("--chat", action="store_true", help="keep answering requests until you type quit")
    mode.add_argument("--demo", action="store_true", help="run the original PawPal+ scheduling demo")
    mode.add_argument("--list-guides", action="store_true", help="list the documents in the knowledge base")

    parser.add_argument("--trace", action="store_true", help="show each step the advisor took")
    parser.add_argument("--full-trace", action="store_true", help="like --trace, with every tool call listed")
    parser.add_argument("--style", choices=STYLES, default=STANDARD_STYLE, help="how the summary is written")
    parser.add_argument(
        "--sources",
        default="all",
        help=f"knowledge sources to use: 'all' or a comma-separated list of {', '.join(ALL_SOURCES)}",
    )
    parser.add_argument(
        "--household",
        metavar="FILE",
        help=f"saved pets and tasks to plan around (default: {DEFAULT_HOUSEHOLD_PATH.name} if it exists)",
    )
    parser.add_argument("--date", metavar="YYYY-MM-DD", help="treat this date as today (default: the real date)")
    parser.add_argument("--save", action="store_true", help="save the planned tasks to the household file")
    parser.add_argument("--no-log", action="store_true", help=f"do not write to {DEFAULT_LOG_PATH.name}")
    return parser


def parse_sources(sources_text: str) -> tuple[str, ...]:
    """Turn the --sources value into a tuple of source names."""
    if sources_text.strip().lower() == "all":
        return ALL_SOURCES
    return tuple(source.strip().lower() for source in sources_text.split(",") if source.strip())


def parse_today(date_text: str | None) -> date:
    """Turn the --date value into a date, defaulting to the real date."""
    if date_text is None:
        return date.today()
    try:
        return date.fromisoformat(date_text)
    except ValueError:
        raise KnowledgeBaseError(f"--date must look like 2026-12-01, got '{date_text}'") from None


def resolve_household_path(household_argument: str | None) -> Path | None:
    """Pick the household file: the one given, else the web app's file if it exists."""
    if household_argument:
        return Path(household_argument)
    return DEFAULT_HOUSEHOLD_PATH if DEFAULT_HOUSEHOLD_PATH.exists() else None


def print_response(response: AdvisorResponse, arguments: argparse.Namespace) -> None:
    """Print one answer with the trace options from the command line."""
    show_trace = arguments.trace or arguments.full_trace
    print(format_response(response, show_trace=show_trace, show_all_tool_calls=arguments.full_trace))


def save_if_approved(response: AdvisorResponse, household_path: Path | None, ask_first: bool) -> None:
    """Save the planned tasks, after asking the owner when running interactively."""
    if not response.has_plan or not response.new_tasks:
        return
    save_path = household_path or DEFAULT_HOUSEHOLD_PATH
    if ask_first:
        reply = input(f"Save these {len(response.new_tasks)} new tasks to {save_path.name}? [y/N] ").strip().lower()
        if reply not in ("y", "yes"):
            print("Not saved.")
            return
    saved_count = save_plan_to_household(response, save_path)
    print(f"Saved {saved_count} task(s) for {response.spec.pet_name} to {save_path}.")


def run_chat(advisor: CareAdvisor, arguments: argparse.Namespace, today: date, household_path: Path | None) -> None:
    """Answer requests one after another until the owner quits."""
    print("PawPal+ care advisor. Describe your pet and your day, or type quit to leave.")
    while True:
        try:
            request = input("\n> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if request.strip().lower() in CHAT_EXIT_WORDS:
            break
        response = advisor.answer(request, today=today, style=arguments.style)
        print_response(response, arguments)
        # In chat the owner reviews each plan and decides whether to keep it.
        save_if_approved(response, household_path, ask_first=True)


def list_guides(advisor: CareAdvisor) -> None:
    """Print every document in the knowledge base."""
    for document in advisor.knowledge_base.documents:
        print(f"{document.doc_id:<24} [{document.source}] {document.title}")
    print(f"\n{len(advisor.knowledge_base.documents)} documents from sources: {', '.join(advisor.knowledge_base.sources)}")


def main(argument_list: list[str] | None = None) -> int:
    """Run the command line app and return its exit code."""
    arguments = build_argument_parser().parse_args(argument_list)

    if arguments.demo:
        # Imported here so the advisor does not depend on the demo.
        from src.original_demo import main as run_original_demo

        run_original_demo()
        return 0

    try:
        today = parse_today(arguments.date)
        household_path = resolve_household_path(arguments.household)
        knowledge_base = load_knowledge_base(household_path=household_path, sources=parse_sources(arguments.sources))
    except KnowledgeBaseError as error:
        # A bad file or option gets a one-line message instead of a stack trace.
        print(f"Could not start: {error}", file=sys.stderr)
        return 1

    logger = None if arguments.no_log else configure_file_logging()
    advisor = CareAdvisor(knowledge_base, logger=logger)

    if arguments.list_guides:
        list_guides(advisor)
    elif arguments.chat:
        run_chat(advisor, arguments, today, household_path)
    elif arguments.ask is not None:
        response = advisor.answer(arguments.ask, today=today, style=arguments.style)
        print_response(response, arguments)
        if arguments.save:
            save_if_approved(response, household_path, ask_first=False)
    else:
        build_argument_parser().print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
