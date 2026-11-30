"""Tests for the TF-IDF retriever."""

from src.retriever import Retriever, remove_negated_words, stem, tokenize


def top_document_id(retriever, query):
    """Helper: the id of the best match for a query, or None."""
    hits = retriever.search(query)
    return hits[0].document.doc_id if hits else None


def test_stem_merges_common_word_endings():
    assert stem("walks") == stem("walking") == stem("walked") == "walk"
    assert stem("puppies") == "puppy"
    assert stem("stitches") == "stitch"
    assert stem("grass") == "grass"  # a double s is not a plural


def test_tokenize_drops_stop_words_and_punctuation():
    assert tokenize("Plan a day for my dog, please!") == ["plan", "day", "dog"]


def test_negated_words_are_removed():
    assert "overweight" not in remove_negated_words("my dog is not overweight")
    assert "arthritis" not in remove_negated_words("a cat with no arthritis")
    # Only the words right after the negation are dropped.
    assert "walks" in remove_negated_words("she is not overweight and loves walks")


def test_health_condition_retrieves_its_note(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    assert top_document_id(retriever, "my dog has arthritis and stiff joints") == "health:arthritis"
    assert top_document_id(retriever, "diabetic cat on insulin") == "health:diabetes"


def test_situation_retrieves_its_note(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    assert top_document_id(retriever, "it is a scorching hot summer day") == "situation:hot-weather"
    assert top_document_id(retriever, "raining and stormy outside") == "situation:rainy-day"


def test_life_stage_words_retrieve_the_matching_routine(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    assert top_document_id(retriever, "daily routine for a puppy") == "routine:dog-young"
    assert top_document_id(retriever, "routine for a pet rabbit hay") == "routine:rabbit-any"


def test_saved_pet_is_found_by_name(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    assert top_document_id(retriever, "Luna") == "pet:luna"


def test_unrelated_query_returns_nothing(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    assert retriever.search("capital of France") == []
    assert retriever.search("") == []


def test_hits_are_sorted_and_report_matched_terms(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    hits = retriever.search("senior dog with arthritis in hot weather")
    similarities = [hit.similarity for hit in hits]
    assert similarities == sorted(similarities, reverse=True)
    arthritis_hit = next(hit for hit in hits if hit.document.doc_id == "health:arthritis")
    assert "arthritis" in arthritis_hit.matched_terms


def test_top_k_limits_the_number_of_hits(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    assert len(retriever.search("dog cat rabbit walk meal water", top_k=3)) == 3


def test_same_query_gives_the_same_ranking_every_time(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    first_run = [(hit.document.doc_id, hit.similarity) for hit in retriever.search("kitten play litter")]
    second_run = [(hit.document.doc_id, hit.similarity) for hit in retriever.search("kitten play litter")]
    assert first_run == second_run


def test_retriever_knows_words_from_any_guide(knowledge_base):
    retriever = Retriever(knowledge_base.documents)
    assert retriever.knows("arthritis")
    assert retriever.knows("Walking")  # stemmed and lower-cased before the lookup
    assert not retriever.knows("stairs")
