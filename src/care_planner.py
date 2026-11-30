"""Care planner: turns retrieved guides into a care plan specification.

This is the "plan" step of the advisor. It picks the routine guide for the
pet, picks the health and situation notes that were retrieved for the
request, and applies each note's adjustments to the routine. The result is a
CarePlanSpec: the list of care needs for the day, the hours that are blocked,
the advice to pass on, and a record of which guide caused each change.

Nothing is scheduled here. Placing tasks on the clock is the agent's job.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date

from src.knowledge_base import HEALTH, HOUSEHOLD, ROUTINE, SITUATION, CareNeed, KnowledgeBase, parse_care_need
from src.request_parser import ALL_LIFE_STAGES, YOUNG, ParsedRequest
from src.retriever import RetrievalHit, stem

# Care time used when the request gives none and there is no saved household.
DEFAULT_CARE_MINUTES = 120

# A note is only applied when the retriever scored it at least this high.
NOTE_MINIMUM_SIMILARITY = 0.05

# The window tag that applies to every task.
ALL_TASKS = "all"

# The id used as the source when a blocked window comes straight from the request.
REQUEST_SOURCE_ID = "request"

# Adjustments run in this order so that a later kind can act on what an earlier kind added.
# For example a duration cap must also apply to a need that another note just added.
ADJUSTMENT_ORDER = ("set_schedule", "set_priority", "add_need", "remove_needs", "cap_duration", "block_window")

# Friendly names for the young life stage of each species.
YOUNG_NAMES = {"dog": "puppy", "cat": "kitten"}


@dataclass
class BlockedWindow:
    """A stretch of the day when some or all tasks must not be scheduled."""

    start: str  # "HH:MM"
    end: str  # "HH:MM"
    applies_to_tag: str  # a need tag such as "outdoor", or ALL_TASKS
    source_id: str
    explanation: str

    def applies_to(self, tags: list[str]) -> bool:
        """True when a task with these tags is affected by the window."""
        return self.applies_to_tag == ALL_TASKS or self.applies_to_tag in tags


@dataclass
class SourceUse:
    """One guide that shaped the plan, with how well it matched the request."""

    doc_id: str
    title: str
    source: str
    similarity: float
    matched_terms: list[str] = field(default_factory=list)


@dataclass
class CarePlanSpec:
    """What the pet needs on the plan day, before anything is put on the clock."""

    pet_name: str
    species: str
    life_stage: str
    age_months: int | None
    plan_date: date
    care_minutes: int
    care_minutes_was_assumed: bool
    care_minutes_source: str = "request"  # "request", "household" or "default"
    age_was_assumed: bool = False  # True when no age was given and the routine depends on age
    needs: list[CareNeed] = field(default_factory=list)
    blocked_windows: list[BlockedWindow] = field(default_factory=list)
    advice: list[tuple[str, str]] = field(default_factory=list)  # (advice text, source id)
    changes: list[str] = field(default_factory=list)  # what each note changed, in plain words
    sources: list[SourceUse] = field(default_factory=list)

    @property
    def life_stage_name(self) -> str:
        """The life stage in everyday words, such as "puppy" or "senior"."""
        if self.life_stage == YOUNG:
            return YOUNG_NAMES.get(self.species, "young")
        return self.life_stage

    def source_ids(self) -> list[str]:
        """The ids of every guide used."""
        return [source.doc_id for source in self.sources]


def _note_was_triggered(hit: RetrievalHit) -> bool:
    """True when one of the note's own trigger keywords matched the request.

    A note also has a summary full of everyday words such as "walk". Matching
    only on those would apply a note to requests that never mention the condition.
    """
    keyword_stems = {stem(keyword) for keyword in hit.document.keywords}
    return any(stem(matched_term) in keyword_stems for matched_term in hit.matched_terms)


def select_notes(hits: list[RetrievalHit], species: str) -> list[RetrievalHit]:
    """Pick the retrieved health and situation notes that apply to this pet."""
    selected = [
        hit
        for hit in hits
        if hit.document.source in (HEALTH, SITUATION)
        and species in hit.document.species
        and hit.similarity >= NOTE_MINIMUM_SIMILARITY
        and _note_was_triggered(hit)
    ]
    # A fixed order makes the plan the same on every run.
    return sorted(selected, key=lambda hit: hit.document.doc_id)


def _similarity_of(doc_id: str, hits: list[RetrievalHit]) -> tuple[float, list[str]]:
    """Return the similarity and matched terms the retriever gave a document."""
    for hit in hits:
        if hit.document.doc_id == doc_id:
            return hit.similarity, hit.matched_terms
    return 0.0, []


def _scale_needs_to_age(needs: list[CareNeed], age_months: int | None, changes: list[str]) -> None:
    """Set the length of needs that grow with age, such as a puppy's walks."""
    for need in needs:
        if need.minutes_per_month_of_age is None or age_months is None:
            continue
        scaled_minutes = age_months * need.minutes_per_month_of_age
        upper_limit = need.max_duration_minutes or scaled_minutes
        need.duration_minutes = max(need.min_duration_minutes, min(scaled_minutes, upper_limit))
        # The age-based length is also the most this pet should do in one session.
        need.max_duration_minutes = need.duration_minutes
        changes.append(
            f"{need.source_id}: each {need.need_id} is {need.duration_minutes} minutes "
            f"({need.minutes_per_month_of_age} minutes per month of age, at {age_months} months)"
        )


def _needs_with_tag(needs: list[CareNeed], tag: str) -> list[CareNeed]:
    """Return the needs that carry a tag."""
    return [need for need in needs if tag in need.tags]


def _apply_adjustment(adjustment: dict, note_id: str, spec: CarePlanSpec) -> None:
    """Apply one adjustment from a note to the plan specification."""
    adjustment_type = adjustment["type"]
    explanation = adjustment.get("explanation", "")

    if adjustment_type == "set_schedule":
        # Replace when and how often the tagged needs happen.
        for need in _needs_with_tag(spec.needs, adjustment["applies_to_tag"]):
            need.labels = list(adjustment["labels"])
            need.preferred_times = list(adjustment["preferred_times"])
            need.fixed_time = bool(adjustment.get("fixed_time", need.fixed_time))
            spec.changes.append(f"{note_id}: {explanation}")

    elif adjustment_type == "set_priority":
        for need in _needs_with_tag(spec.needs, adjustment["applies_to_tag"]):
            if need.priority != adjustment["priority"]:
                need.priority = adjustment["priority"]
                spec.changes.append(f"{note_id}: {explanation}")

    elif adjustment_type == "add_need":
        # Some additions are only for certain species, such as leash potty breaks for dogs.
        allowed_species = adjustment.get("species")
        if allowed_species and spec.species not in allowed_species:
            return
        new_need = parse_care_need(adjustment["need"], note_id)
        # The routine may already cover it, as a puppy's routine already has potty breaks.
        if any(need.need_id == new_need.need_id for need in spec.needs):
            return
        spec.needs.append(new_need)
        spec.changes.append(f'{note_id}: added "{new_need.labels[0]}" ({new_need.times_per_day}x a day)')

    elif adjustment_type == "remove_needs":
        removed = _needs_with_tag(spec.needs, adjustment["applies_to_tag"])
        if removed:
            spec.needs = [need for need in spec.needs if need not in removed]
            spec.changes.append(f"{note_id}: {explanation}")

    elif adjustment_type == "cap_duration":
        maximum_minutes = int(adjustment["max_minutes"])
        for need in _needs_with_tag(spec.needs, adjustment["applies_to_tag"]):
            # Record the cap even when the need is already short, so saved tasks are checked against it.
            need.max_duration_minutes = min(need.max_duration_minutes or maximum_minutes, maximum_minutes)
            if need.duration_minutes > maximum_minutes:
                spec.changes.append(
                    f"{note_id}: {need.need_id} cut from {need.duration_minutes} to {maximum_minutes} minutes"
                )
                need.duration_minutes = maximum_minutes
                need.min_duration_minutes = min(need.min_duration_minutes, maximum_minutes)

    elif adjustment_type == "block_window":
        # The change line is written later, once the owner's own hours have been applied.
        spec.blocked_windows.append(
            BlockedWindow(adjustment["start"], adjustment["end"], adjustment["applies_to_tag"], note_id, explanation)
        )


def build_care_plan_spec(
    parsed: ParsedRequest,
    hits: list[RetrievalHit],
    knowledge_base: KnowledgeBase,
) -> CarePlanSpec | None:
    """Build the day's care needs from the request and the retrieved guides.

    Returns None when there is no routine guide for the pet, which the advisor
    reports as a request it cannot plan.
    """
    if parsed.species is None or parsed.life_stage is None:
        return None
    routine_guide = knowledge_base.find_routine_guide(parsed.species, parsed.life_stage)
    if routine_guide is None:
        return None

    # --- Care time: the request first, then the saved household, then a default.
    household_owner = knowledge_base.household_owner
    if parsed.care_minutes is not None:
        care_minutes, care_minutes_source = parsed.care_minutes, "request"
    elif household_owner is not None:
        care_minutes, care_minutes_source = household_owner.available_minutes, "household"
    else:
        care_minutes, care_minutes_source = DEFAULT_CARE_MINUTES, "default"

    spec = CarePlanSpec(
        pet_name=parsed.pet_name or f"Your {parsed.species}",
        species=parsed.species,
        life_stage=parsed.life_stage,
        age_months=parsed.age_months,
        plan_date=parsed.plan_date,
        care_minutes=care_minutes,
        care_minutes_was_assumed=care_minutes_source != "request",
        care_minutes_source=care_minutes_source,
        # Copies, so that adjusting this plan never changes the knowledge base.
        needs=copy.deepcopy(routine_guide.care_needs),
    )
    # A guide written for every life stage, like the rabbit guide, gives the same plan at any age.
    guide_depends_on_age = len(routine_guide.life_stages) < len(ALL_LIFE_STAGES)
    spec.age_was_assumed = parsed.life_stage_was_assumed and guide_depends_on_age

    # --- Record the routine guide and the saved pet as sources.
    routine_similarity, routine_terms = _similarity_of(routine_guide.doc_id, hits)
    spec.sources.append(SourceUse(routine_guide.doc_id, routine_guide.title, ROUTINE, routine_similarity, routine_terms))
    if parsed.saved_pet is not None:
        pet_doc_id = f"pet:{parsed.saved_pet.name.lower()}"
        pet_similarity, pet_terms = _similarity_of(pet_doc_id, hits)
        spec.sources.append(SourceUse(pet_doc_id, f"{parsed.saved_pet.name}'s saved profile", HOUSEHOLD, pet_similarity, pet_terms))
    spec.advice.extend((advice_text, routine_guide.doc_id) for advice_text in routine_guide.advice)

    _scale_needs_to_age(spec.needs, parsed.age_months, spec.changes)

    # --- Apply the retrieved notes, one kind of adjustment at a time.
    selected_notes = select_notes(hits, parsed.species)
    for adjustment_type in ADJUSTMENT_ORDER:
        for note_hit in selected_notes:
            for adjustment in note_hit.document.adjustments:
                if adjustment["type"] == adjustment_type:
                    _apply_adjustment(adjustment, note_hit.document.doc_id, spec)
    for note_hit in selected_notes:
        note = note_hit.document
        spec.sources.append(SourceUse(note.doc_id, note.title, note.source, note_hit.similarity, note_hit.matched_terms))
        spec.advice.extend((advice_text, note.doc_id) for advice_text in note.advice)

    # --- Hours the owner gave in the request replace the workday note's default hours.
    if parsed.owner_away_window is not None:
        away_start, away_end = parsed.owner_away_window
        whole_day_windows = [window for window in spec.blocked_windows if window.applies_to_tag == ALL_TASKS]
        if whole_day_windows:
            for window in whole_day_windows:
                window.start, window.end = away_start, away_end
        else:
            spec.blocked_windows.append(
                BlockedWindow(away_start, away_end, ALL_TASKS, REQUEST_SOURCE_ID, "nothing is scheduled while the owner is out")
            )

    # --- Describe each blocked window with its final hours.
    for window in spec.blocked_windows:
        spec.changes.append(f"{window.source_id}: {window.explanation} ({window.start} to {window.end})")

    return spec
