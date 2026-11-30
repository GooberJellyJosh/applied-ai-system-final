"""PawPal+ web app: the original scheduler screens plus the care advisor."""

import os
from datetime import date
from pathlib import Path

import streamlit as st

from src.advisor import AdvisorResponse, CareAdvisor
from src.app_logging import configure_file_logging
from src.knowledge_base import KnowledgeBaseError, load_knowledge_base
from src.pawpal_system import Owner, Pet, Scheduler, Task
from src.response_writer import CHECKLIST_STYLE, STYLES

# The saved household. The environment variable lets tests point the app at a temporary file.
DATA_FILE = Path(os.environ.get("PAWPAL_DATA_FILE", Path(__file__).with_name("data.json")))
PRIORITY_ICON = {"high": "🔴 high", "medium": "🟡 medium", "low": "🟢 low"}
SPECIES_ICON = {"dog": "🐶", "cat": "🐱", "other": "🐾"}

st.set_page_config(page_title="PawPal+", page_icon="🐾", layout="centered")


def save() -> None:
    """Persist the owner so pets and tasks survive an app restart."""
    st.session_state.owner.save_to_json(DATA_FILE)


def task_rows(tasks: list[Task]) -> list[dict]:
    """Turn tasks into rows for st.table / st.dataframe."""
    return [
        {
            "Time": f"{task.time}–{task.end_time}",
            "Pet": task.pet_name,
            "Task": task.description,
            "Min": task.duration_minutes,
            "Priority": PRIORITY_ICON[task.priority],
            "Repeats": task.frequency,
            "Status": "✅ done" if task.completed else "⏳ pending",
        }
        for task in tasks
    ]


def ask_advisor(request_text: str, style: str) -> AdvisorResponse | None:
    """Send a request to the care advisor, planning around the saved household if there is one."""
    try:
        knowledge_base = load_knowledge_base(household_path=DATA_FILE if DATA_FILE.exists() else None)
    except KnowledgeBaseError as error:
        st.error(f"The care guides could not be loaded: {error}")
        return None
    advisor = CareAdvisor(knowledge_base, logger=configure_file_logging())
    return advisor.answer(request_text, style=style)


def show_advisor_response(response: AdvisorResponse) -> None:
    """Show the advisor's answer: status, summary, schedule, warnings, advice and trace."""
    if not response.has_plan:
        # Refusals and emergencies are shown as a message, never as a schedule.
        show_message = st.error if response.status == "emergency" else st.warning
        show_message(response.message)
        return

    status_column, confidence_column, time_column = st.columns(3)
    status_column.metric("Status", response.status)
    confidence_column.metric("Confidence", f"{response.confidence.value:.2f} ({response.confidence.level})")
    time_column.metric("Care time used", f"{response.minutes_used}/{response.spec.care_minutes} min")

    if response.style == CHECKLIST_STYLE:
        st.code(response.summary, language=None)
    else:
        st.write(response.summary)
        st.table(
            [
                {
                    "Time": f"{planned.task.time}–{planned.task.end_time}",
                    "Pet": planned.task.pet_name,
                    "Task": planned.task.description,
                    "Min": planned.task.duration_minutes,
                    "Priority": PRIORITY_ICON[planned.task.priority],
                    "Source": planned.source_id,
                }
                for planned in response.scheduled
            ]
        )
    if response.left_out:
        st.info("Left out: " + "; ".join(f"{planned.task.description} ({reason})" for planned, reason in response.left_out))
    for warning in response.warnings:
        st.warning(warning)
    for advice_text, source_id in response.advice:
        st.caption(f"💡 {advice_text} [{source_id}]")
    with st.expander("How the advisor got here"):
        st.write(f"Self-check: {response.check_report.summary()}, after {response.revision_count} revision(s)")
        for step_number, step in enumerate(response.trace, start=1):
            st.write(f"{step_number}. **{step.stage}**: {step.detail}")


def add_planned_tasks_to_schedule(response: AdvisorResponse) -> int:
    """Copy the tasks the advisor added into the owner's schedule. Returns how many were added."""
    current_owner: Owner = st.session_state.owner
    pet = current_owner.get_pet(response.spec.pet_name)
    if pet is None:
        pet = Pet(response.spec.pet_name, response.spec.species, (response.spec.age_months or 0) // 12)
        current_owner.add_pet(pet)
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
    save()
    return len(response.new_tasks)


# Streamlit reruns this script on every interaction, so the Owner lives in
# session_state and is only created (or loaded from disk) the first time.
if "owner" not in st.session_state:
    st.session_state.owner = Owner.load_from_json(DATA_FILE) if DATA_FILE.exists() else Owner("Jordan")

owner: Owner = st.session_state.owner
scheduler = Scheduler(owner)

st.title("🐾 PawPal+")
st.caption("Plan your pets' day: walks, meals, meds, and appointments, sorted and checked for clashes.")

# --- Sidebar: owner settings ---------------------------------------------
with st.sidebar:
    st.header("Owner")
    name = st.text_input("Owner name", value=owner.name)
    budget = st.slider("Pet care time available today (min)", 15, 600, owner.available_minutes, step=15)
    if (name, budget) != (owner.name, owner.available_minutes):
        owner.name, owner.available_minutes = name, budget
        save()
    st.divider()
    st.subheader("Pets")
    if owner.pets:
        for pet in owner.pets:
            st.write(f"{SPECIES_ICON.get(pet.species, '🐾')} **{pet.name}** · {pet.species}, {pet.age} yr · {pet.task_count} tasks")
    else:
        st.caption("No pets yet.")
    st.caption(f"Data is saved automatically to `{DATA_FILE.name}`.")

# --- Add a pet -----------------------------------------------------------
with st.expander("➕ Add a pet", expanded=not owner.pets):
    with st.form("add_pet", clear_on_submit=True):
        name_column, species_column, age_column = st.columns(3)
        pet_name = name_column.text_input("Pet name")
        species = species_column.selectbox("Species", ["dog", "cat", "other"])
        age = age_column.number_input("Age", min_value=0, max_value=40, value=1)
        if st.form_submit_button("Add pet"):
            if not pet_name.strip():
                st.error("Please enter a pet name.")
            else:
                try:
                    owner.add_pet(Pet(pet_name.strip(), species, int(age)))
                    save()
                    st.success(f"Added {pet_name.strip()}!")
                except ValueError as error:
                    st.error(str(error))

# --- Ask the care advisor ---------------------------------------------------
st.subheader("💬 Ask the care advisor")
st.caption(
    "Describe a pet and your day in plain English. The advisor looks up its care guides, drafts a schedule "
    "around the tasks you already have, checks its own work, and fixes what it can."
)
with st.form("ask_advisor"):
    request_text = st.text_input(
        "Request", placeholder="Plan tomorrow for Biscuit, my 4 month old puppy. I have 90 minutes."
    )
    summary_style = st.radio("Summary style", STYLES, horizontal=True)
    if st.form_submit_button("Plan the day", type="primary"):
        st.session_state.advisor_response = ask_advisor(request_text, summary_style)

advisor_response = st.session_state.get("advisor_response")
if advisor_response is not None:
    show_advisor_response(advisor_response)
    # Nothing is added to the schedule until the owner has read the plan and approves it.
    if advisor_response.has_plan and advisor_response.new_tasks:
        if st.button(f"Add these {len(advisor_response.new_tasks)} tasks to my schedule"):
            added_count = add_planned_tasks_to_schedule(advisor_response)
            st.session_state.flash = f"Added {added_count} tasks for {advisor_response.spec.pet_name}."
            del st.session_state.advisor_response
            st.rerun()

st.divider()

if not owner.pets:
    st.info("Add your first pet above to start scheduling tasks.")
    st.stop()

# --- Schedule a task -----------------------------------------------------
with st.expander("🗓️ Schedule a task", expanded=True):
    with st.form("add_task", clear_on_submit=True):
        pet_column, task_column = st.columns(2)
        target = pet_column.selectbox("Pet", [pet.name for pet in owner.pets])
        title = task_column.text_input("Task", value="Morning walk")
        date_column, time_column, duration_column = st.columns(3)
        task_day = date_column.date_input("Date", value=date.today())
        time_value = time_column.time_input("Time")
        duration = duration_column.number_input("Duration (min)", min_value=1, max_value=240, value=20)
        priority_column, repeat_column = st.columns(2)
        priority = priority_column.selectbox("Priority", ["low", "medium", "high"], index=2)
        frequency = repeat_column.selectbox("Repeats", ["once", "daily", "weekly"])
        if st.form_submit_button("Add task"):
            if not title.strip():
                st.error("Please enter a task name.")
            else:
                new_task = Task(title.strip(), time_value.strftime("%H:%M"), int(duration),
                                priority, frequency, due_date=task_day)
                owner.get_pet(target).add_task(new_task)
                save()
                st.success(f"Scheduled '{new_task.description}' for {target} at {new_task.time}.")
                # Only show the conflicts that involve the task that was just added.
                clashes = [
                    conflict_warning
                    for conflict_warning in scheduler.detect_conflicts()
                    if f"'{new_task.description}'" in conflict_warning
                ]
                for warning in clashes:
                    st.warning(f"Heads up: {warning}")

    slot_minutes = st.number_input("Need a free slot? Length (min)", min_value=5, max_value=240, value=30, step=5)
    slot = scheduler.find_next_available_slot(int(slot_minutes))
    if slot:
        st.caption(f"💡 Next free {int(slot_minutes)}-minute slot today: **{slot}**")
    else:
        st.caption(f"No free {int(slot_minutes)}-minute slot left today between 07:00 and 22:00.")

st.divider()

# --- Schedule view -------------------------------------------------------
st.subheader("📋 Schedule")
day_column, pet_filter_column, status_filter_column, sort_column = st.columns(4)
view_day = day_column.date_input("Day", value=date.today(), key="view_day")
pet_filter = pet_filter_column.selectbox("Show pet", ["All pets"] + [pet.name for pet in owner.pets])
status_filter = status_filter_column.selectbox("Status", ["All", "Pending", "Done"])
sort_mode = sort_column.selectbox("Sort by", ["Time", "Priority"])

day_tasks = scheduler.get_todays_tasks(view_day)
shown = scheduler.filter_tasks(
    day_tasks,
    pet_name=None if pet_filter == "All pets" else pet_filter,
    completed={"All": None, "Pending": False, "Done": True}[status_filter],
)
shown = scheduler.sort_by_priority(shown) if sort_mode == "Priority" else scheduler.sort_by_time(shown)

conflicts = scheduler.detect_conflicts(day_tasks)
if conflicts:
    st.warning(f"**{len(conflicts)} scheduling conflict(s)** — you can't be in two places at once:")
    for warning in conflicts:
        st.markdown(f"- {warning}")
elif day_tasks:
    st.success("No conflicts: every pending task has its own time slot.")

if shown:
    st.table(task_rows(shown))
else:
    st.info("No tasks match these filters for this day.")

# --- Complete a task -----------------------------------------------------
pending = scheduler.filter_tasks(day_tasks, completed=False)
if pending:
    labels = {f"{task.time} · {task.pet_name} · {task.description}": task for task in pending}

    def complete_selected() -> None:
        task = labels[st.session_state.task_to_complete]
        upcoming = scheduler.mark_task_complete(task)
        save()
        msg = f"Marked '{task.description}' done."
        if upcoming:
            msg += f" Next {task.frequency} occurrence scheduled for {upcoming.due_date:%a %b %d}."
        st.session_state.flash = msg

    task_select_column, complete_button_column = st.columns([3, 1], vertical_alignment="bottom")
    task_select_column.selectbox("Mark a task complete", list(labels), key="task_to_complete")
    complete_button_column.button("✅ Complete", on_click=complete_selected)

if "flash" in st.session_state:
    st.success(st.session_state.pop("flash"))

st.divider()

# --- Daily plan ----------------------------------------------------------
st.subheader("🧠 Daily plan")
st.caption(
    f"Fits the day's pending tasks into your {owner.available_minutes} minutes of care time, "
    "highest priority first, and explains each choice."
)
if st.button("Generate plan", type="primary"):
    plan = scheduler.generate_daily_plan(view_day)
    if not plan.scheduled and not plan.skipped:
        st.info("Nothing pending for this day.")
    else:
        planned_metric, minutes_metric, skipped_metric = st.columns(3)
        planned_metric.metric("Tasks planned", len(plan.scheduled))
        minutes_metric.metric("Minutes used", f"{plan.minutes_used}/{plan.minutes_available}")
        skipped_metric.metric("Skipped", len(plan.skipped))
        if plan.scheduled:
            st.table(task_rows(plan.scheduled))
        if plan.skipped:
            st.warning(
                "Not enough time for: " + ", ".join(f"{task.pet_name}'s {task.description}" for task in plan.skipped)
                + ". Raise your available time in the sidebar or reschedule them."
            )
        with st.expander("Why this plan?"):
            for reason in plan.reasons:
                st.write(reason)
