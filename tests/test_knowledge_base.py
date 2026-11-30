"""Tests for loading the care guides and the saved household."""

import json

import pytest

from src.knowledge_base import (
    HEALTH,
    HOUSEHOLD,
    ROUTINE,
    SITUATION,
    KnowledgeBaseError,
    load_emergency_signs,
    load_knowledge_base,
    parse_care_need,
)
from tests.conftest import SAMPLE_HOUSEHOLD_PATH

# A minimal valid care need that individual tests can break one field at a time.
VALID_NEED = {
    "need_id": "meal",
    "labels": ["Breakfast", "Dinner"],
    "tags": ["meal"],
    "duration_minutes": 10,
    "min_duration_minutes": 5,
    "priority": "high",
    "preferred_times": ["7:30", "18:00"],
    "match_keywords": ["Breakfast"],
}


def test_every_source_loads_documents(knowledge_base):
    assert len(knowledge_base.documents_from(ROUTINE)) == 7
    assert len(knowledge_base.documents_from(HEALTH)) == 7
    assert len(knowledge_base.documents_from(SITUATION)) == 3
    assert len(knowledge_base.documents_from(HOUSEHOLD)) == 2


def test_document_ids_are_unique(knowledge_base):
    document_ids = [document.doc_id for document in knowledge_base.documents]
    assert len(document_ids) == len(set(document_ids))


def test_routine_guide_exists_for_every_supported_species_and_stage(knowledge_base):
    for species in ("dog", "cat", "rabbit"):
        for life_stage in ("young", "adult", "senior"):
            guide = knowledge_base.find_routine_guide(species, life_stage)
            assert guide is not None, f"no routine guide for {life_stage} {species}"
            assert guide.care_needs, f"{guide.doc_id} lists no care needs"


def test_unknown_species_has_no_routine_guide(knowledge_base):
    assert knowledge_base.find_routine_guide("parrot", "adult") is None
    assert knowledge_base.supported_species() == ["dog", "cat", "rabbit"]


def test_household_is_skipped_without_a_path():
    knowledge_base = load_knowledge_base()
    assert knowledge_base.household_owner is None
    assert knowledge_base.documents_from(HOUSEHOLD) == []


def test_saved_pet_becomes_a_document(knowledge_base):
    luna_document = knowledge_base.get("pet:luna")
    assert luna_document.pet.species == "cat"
    assert "Thyroid pill" in luna_document.summary


def test_sources_argument_limits_what_is_loaded():
    routine_only = load_knowledge_base(household_path=SAMPLE_HOUSEHOLD_PATH, sources=(ROUTINE,))
    assert {document.source for document in routine_only.documents} == {ROUTINE}
    assert routine_only.household_owner is None


def test_unknown_source_is_rejected():
    with pytest.raises(KnowledgeBaseError, match="unknown source"):
        load_knowledge_base(sources=("horoscope",))


def test_care_need_times_are_zero_padded_and_keywords_lowercased():
    need = parse_care_need(VALID_NEED, "test:guide")
    assert need.preferred_times == ["07:30", "18:00"]
    assert need.match_keywords == ["breakfast"]
    assert need.times_per_day == 2


@pytest.mark.parametrize(
    "broken_field, broken_value, expected_message",
    [
        ("priority", "urgent", "priority"),
        ("preferred_times", ["07:30"], "one label for each"),
        ("preferred_times", ["25:99", "18:00"], "not a valid HH:MM"),
        ("min_duration_minutes", 30, "durations"),
        ("duration_minutes", 0, "durations"),
    ],
)
def test_bad_care_need_is_rejected_with_a_clear_message(broken_field, broken_value, expected_message):
    broken_need = {**VALID_NEED, broken_field: broken_value}
    with pytest.raises(KnowledgeBaseError, match=expected_message):
        parse_care_need(broken_need, "test:guide")


def test_missing_guides_directory_raises_clear_error(tmp_path):
    with pytest.raises(KnowledgeBaseError, match="guide file not found"):
        load_knowledge_base(guides_directory=tmp_path)


def test_unknown_adjustment_type_is_rejected(tmp_path):
    bad_note = {
        "guides": [
            {"id": "health:bad", "title": "Bad", "summary": "Bad note", "adjustments": [{"type": "double_everything"}]}
        ]
    }
    (tmp_path / "routine_care.json").write_text(json.dumps({"guides": []}))
    (tmp_path / "health_notes.json").write_text(json.dumps(bad_note))
    (tmp_path / "situation_notes.json").write_text(json.dumps({"guides": []}))
    with pytest.raises(KnowledgeBaseError, match="unknown type"):
        load_knowledge_base(guides_directory=tmp_path)


def test_corrupt_household_file_raises_clear_error(tmp_path):
    corrupt_file = tmp_path / "household.json"
    corrupt_file.write_text("{ this is not json")
    with pytest.raises(KnowledgeBaseError, match="could not be read"):
        load_knowledge_base(household_path=corrupt_file)


def test_emergency_signs_load_all_word_lists():
    signs = load_emergency_signs()
    assert "chocolate" in signs["toxic_items"]
    assert "seizure" in signs["urgent_symptoms"]
    assert "ate" in signs["ingestion_verbs"]
    assert "ibuprofen" in signs["medication_words"]
    assert "dose" in signs["dose_words"]
