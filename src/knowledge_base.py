"""Knowledge base for the care advisor.

Loads the care guide files in data/care_guides/ and, when one is given, the
owner's saved household. Every guide and every saved pet becomes one
GuideDocument that the retriever can search.

There are four sources:
    routine    - everyday care by species and life stage
    health     - how a health condition changes the routine
    situation  - how the weather or the owner's day changes the routine
    household  - the pets and tasks the owner has already saved
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from src.pawpal_system import PRIORITIES, Owner, Pet

# Names of the four knowledge sources.
ROUTINE = "routine"
HEALTH = "health"
SITUATION = "situation"
HOUSEHOLD = "household"
ALL_SOURCES = (ROUTINE, HEALTH, SITUATION, HOUSEHOLD)

# Which file holds the guides for each source.
GUIDE_FILES = {
    ROUTINE: "routine_care.json",
    HEALTH: "health_notes.json",
    SITUATION: "situation_notes.json",
}
EMERGENCY_SIGNS_FILE = "emergency_signs.json"

# Default locations, relative to the project root.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GUIDES_DIRECTORY = PROJECT_ROOT / "data" / "care_guides"

# The kinds of change a health or situation note is allowed to make.
ADJUSTMENT_TYPES = ("cap_duration", "block_window", "add_need", "remove_needs", "set_schedule", "set_priority")


class KnowledgeBaseError(ValueError):
    """Raised when a guide file is missing, unreadable, or has a bad entry."""


@dataclass
class CareNeed:
    """One thing a pet needs every day, such as two walks or three meals."""

    need_id: str
    labels: list[str]  # one task name per occurrence, e.g. ["Breakfast", "Dinner"]
    tags: list[str]  # categories such as "exercise", "outdoor", "meal"
    duration_minutes: int
    min_duration_minutes: int  # the shortest this task can be cut to when time is tight
    priority: str
    preferred_times: list[str]  # one "HH:MM" start per occurrence
    match_keywords: list[str]  # words that show a saved task already covers this need
    why: str  # the guide's reason, shown to the owner
    source_id: str  # the guide this need came from
    max_duration_minutes: int | None = None  # upper limit per session, if the guide sets one
    minutes_per_month_of_age: int | None = None  # for needs whose length grows with age
    max_gap_hours: int | None = None  # longest allowed gap between occurrences
    fixed_time: bool = False  # True when the task must stay at its preferred time

    @property
    def times_per_day(self) -> int:
        """How many times a day this need happens."""
        return len(self.preferred_times)


@dataclass
class GuideDocument:
    """One searchable document: a care guide, a note, or a saved pet."""

    doc_id: str
    source: str
    title: str
    summary: str
    species: list[str] = field(default_factory=list)
    life_stages: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    care_needs: list[CareNeed] = field(default_factory=list)
    adjustments: list[dict] = field(default_factory=list)
    advice: list[str] = field(default_factory=list)
    pet: Pet | None = None  # only set for household documents

    @property
    def searchable_text(self) -> str:
        """The text the retriever indexes for this document."""
        parts = [self.title, self.summary]
        # Trigger keywords are repeated so they weigh more than the summary wording.
        parts.extend(self.keywords)
        parts.extend(self.keywords)
        for need in self.care_needs:
            parts.extend(need.labels)
            parts.append(need.why)
        return " ".join(parts)


@dataclass
class KnowledgeBase:
    """All loaded documents plus the saved household they came from."""

    documents: list[GuideDocument]
    household_owner: Owner | None = None
    sources: tuple[str, ...] = ALL_SOURCES

    def get(self, doc_id: str) -> GuideDocument | None:
        """Return the document with this id, or None."""
        for document in self.documents:
            if document.doc_id == doc_id:
                return document
        return None

    def documents_from(self, source: str) -> list[GuideDocument]:
        """Return every document that came from one source."""
        return [document for document in self.documents if document.source == source]

    def find_routine_guide(self, species: str, life_stage: str) -> GuideDocument | None:
        """Return the routine guide written for this species and life stage."""
        for document in self.documents_from(ROUTINE):
            if species in document.species and life_stage in document.life_stages:
                return document
        return None

    def supported_species(self) -> list[str]:
        """Return every species that has at least one routine guide."""
        species_names = []
        for document in self.documents_from(ROUTINE):
            for species in document.species:
                if species not in species_names:
                    species_names.append(species)
        return species_names


def _require(raw_entry: dict, key: str, where: str):
    """Return raw_entry[key], or raise a clear error naming the missing field."""
    if key not in raw_entry:
        raise KnowledgeBaseError(f"{where}: missing required field '{key}'")
    return raw_entry[key]


def _validate_clock_time(clock_time: str, where: str) -> str:
    """Check that a time is written as "HH:MM" and return it zero-padded."""
    try:
        return datetime.strptime(clock_time, "%H:%M").strftime("%H:%M")
    except (TypeError, ValueError):
        raise KnowledgeBaseError(f"{where}: '{clock_time}' is not a valid HH:MM time") from None


def parse_care_need(raw_need: dict, source_id: str) -> CareNeed:
    """Turn one care-need entry from a guide file into a validated CareNeed."""
    where = f"{source_id} need '{raw_need.get('need_id', '?')}'"
    labels = list(_require(raw_need, "labels", where))
    preferred_times = [_validate_clock_time(time, where) for time in _require(raw_need, "preferred_times", where)]
    priority = _require(raw_need, "priority", where)
    duration_minutes = int(_require(raw_need, "duration_minutes", where))
    min_duration_minutes = int(raw_need.get("min_duration_minutes", duration_minutes))

    # Each occurrence needs both a name and a time, so the two lists must line up.
    if len(labels) != len(preferred_times) or not labels:
        raise KnowledgeBaseError(f"{where}: needs one label for each preferred time")
    if priority not in PRIORITIES:
        raise KnowledgeBaseError(f"{where}: priority must be one of {PRIORITIES}")
    if not 0 < min_duration_minutes <= duration_minutes:
        raise KnowledgeBaseError(f"{where}: durations must be positive and min <= normal")

    return CareNeed(
        need_id=_require(raw_need, "need_id", where),
        labels=labels,
        tags=list(raw_need.get("tags", [])),
        duration_minutes=duration_minutes,
        min_duration_minutes=min_duration_minutes,
        priority=priority,
        preferred_times=preferred_times,
        match_keywords=[keyword.lower() for keyword in raw_need.get("match_keywords", [])],
        why=raw_need.get("why", ""),
        source_id=source_id,
        max_duration_minutes=raw_need.get("max_duration_minutes"),
        minutes_per_month_of_age=raw_need.get("minutes_per_month_of_age"),
        max_gap_hours=raw_need.get("max_gap_hours"),
        fixed_time=bool(raw_need.get("fixed_time", False)),
    )


def _validate_adjustment(adjustment: dict, source_id: str) -> None:
    """Check that a note's adjustment is one of the known kinds and is complete."""
    adjustment_type = adjustment.get("type")
    where = f"{source_id} adjustment '{adjustment_type}'"
    if adjustment_type not in ADJUSTMENT_TYPES:
        raise KnowledgeBaseError(f"{where}: unknown type, expected one of {ADJUSTMENT_TYPES}")
    if adjustment_type == "add_need":
        # Parsing the embedded need validates it; the result is rebuilt later.
        parse_care_need(_require(adjustment, "need", where), source_id)
    elif adjustment_type == "block_window":
        _validate_clock_time(_require(adjustment, "start", where), where)
        _validate_clock_time(_require(adjustment, "end", where), where)
        _require(adjustment, "applies_to_tag", where)
    elif adjustment_type == "cap_duration":
        _require(adjustment, "applies_to_tag", where)
        if int(_require(adjustment, "max_minutes", where)) <= 0:
            raise KnowledgeBaseError(f"{where}: max_minutes must be positive")
    elif adjustment_type == "set_schedule":
        times = _require(adjustment, "preferred_times", where)
        if len(times) != len(_require(adjustment, "labels", where)):
            raise KnowledgeBaseError(f"{where}: needs one label for each preferred time")
    elif adjustment_type == "set_priority":
        if _require(adjustment, "priority", where) not in PRIORITIES:
            raise KnowledgeBaseError(f"{where}: priority must be one of {PRIORITIES}")
    else:  # remove_needs
        _require(adjustment, "applies_to_tag", where)


def _read_json(path: Path) -> dict:
    """Read a JSON file, turning any failure into a KnowledgeBaseError."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise KnowledgeBaseError(f"guide file not found: {path}") from None
    except json.JSONDecodeError as error:
        raise KnowledgeBaseError(f"{path.name} is not valid JSON: {error}") from None


def _load_guide_file(path: Path, source: str) -> list[GuideDocument]:
    """Load every guide in one file as a GuideDocument."""
    documents = []
    for raw_guide in _read_json(path).get("guides", []):
        doc_id = _require(raw_guide, "id", path.name)
        for adjustment in raw_guide.get("adjustments", []):
            _validate_adjustment(adjustment, doc_id)
        documents.append(
            GuideDocument(
                doc_id=doc_id,
                source=source,
                title=_require(raw_guide, "title", doc_id),
                summary=_require(raw_guide, "summary", doc_id),
                species=list(raw_guide.get("species", [])),
                life_stages=list(raw_guide.get("life_stages", [])),
                keywords=[keyword.lower() for keyword in raw_guide.get("keywords", [])],
                care_needs=[parse_care_need(raw_need, doc_id) for raw_need in raw_guide.get("care_needs", [])],
                adjustments=list(raw_guide.get("adjustments", [])),
                advice=list(raw_guide.get("advice", [])),
            )
        )
    return documents


def _household_documents(owner: Owner) -> list[GuideDocument]:
    """Describe each saved pet as a document, so a pet can be found by name."""
    documents = []
    for pet in owner.pets:
        task_names = ", ".join(task.description for task in pet.tasks) or "no saved tasks"
        documents.append(
            GuideDocument(
                doc_id=f"pet:{pet.name.lower()}",
                source=HOUSEHOLD,
                title=f"{pet.name}, a saved {pet.species}",
                summary=f"{pet.name} is a {pet.age} year old {pet.species}. Saved tasks: {task_names}.",
                species=[pet.species],
                keywords=[pet.name.lower()],
                pet=pet,
            )
        )
    return documents


def load_household(household_path: str | Path) -> Owner:
    """Load the owner's saved pets and tasks, with a clear error if the file is bad."""
    path = Path(household_path)
    try:
        return Owner.load_from_json(path)
    except FileNotFoundError:
        raise KnowledgeBaseError(f"household file not found: {path}") from None
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise KnowledgeBaseError(f"household file {path.name} could not be read: {error}") from None


def load_knowledge_base(
    guides_directory: str | Path = DEFAULT_GUIDES_DIRECTORY,
    household_path: str | Path | None = None,
    sources: tuple[str, ...] = ALL_SOURCES,
) -> KnowledgeBase:
    """Build the knowledge base from the chosen sources.

    `sources` lets the evaluation compare the full system with a smaller one,
    for example routine guides only.
    """
    unknown_sources = [source for source in sources if source not in ALL_SOURCES]
    if unknown_sources:
        raise KnowledgeBaseError(f"unknown source(s) {unknown_sources}, expected some of {ALL_SOURCES}")

    documents: list[GuideDocument] = []
    for source, file_name in GUIDE_FILES.items():
        if source in sources:
            documents.extend(_load_guide_file(Path(guides_directory) / file_name, source))

    household_owner = None
    if HOUSEHOLD in sources and household_path is not None:
        household_owner = load_household(household_path)
        documents.extend(_household_documents(household_owner))

    # Two documents with the same id would make sources ambiguous in the answer.
    seen_ids = set()
    for document in documents:
        if document.doc_id in seen_ids:
            raise KnowledgeBaseError(f"duplicate document id '{document.doc_id}'")
        seen_ids.add(document.doc_id)

    return KnowledgeBase(documents=documents, household_owner=household_owner, sources=tuple(sources))


def load_emergency_signs(guides_directory: str | Path = DEFAULT_GUIDES_DIRECTORY) -> dict[str, list[str]]:
    """Load the emergency and medication wording used by the input guardrail."""
    raw_signs = _read_json(Path(guides_directory) / EMERGENCY_SIGNS_FILE)
    required_lists = ("ingestion_verbs", "toxic_items", "urgent_symptoms", "medication_words", "dose_words")
    return {
        list_name: [phrase.lower() for phrase in _require(raw_signs, list_name, EMERGENCY_SIGNS_FILE)]
        for list_name in required_lists
    }
