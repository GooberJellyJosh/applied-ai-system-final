"""TF-IDF retriever for the care advisor.

Scores every document in the knowledge base against a request and returns the
closest ones. It uses only the standard library, so the same request always
gives the same result and there is nothing to download.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from src.knowledge_base import GuideDocument

# Common words that say nothing about which guide is relevant.
STOP_WORDS = frozenset(
    """
    a an and are as at be been but by can could do does for from had has have he her his how i
    if in into is it its just me my need needs of on or our please she so some than that the
    their them then there these they this to too up us was we what when which who will with
    would you your about also any all each every very
    """.split()
)

# Words that flip the meaning of what follows, as in "not overweight".
NEGATION_WORDS = frozenset({"not", "no", "never", "without", "isn't", "isnt", "aren't", "arent", "doesn't", "doesnt"})
# How many words after a negation are treated as negated.
NEGATION_REACH = 2

WORD_PATTERN = re.compile(r"[a-z0-9']+")


def stem(word: str) -> str:
    """Cut common endings so "walks", "walking" and "walked" all become "walk"."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 5 and word.endswith("ing"):
        return word[:-3]
    if len(word) > 4 and word.endswith("ed"):
        return word[:-2]
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    # Words such as "arthritis" and "virus" end in s but are not plurals.
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "is", "us")):
        return word[:-1]
    return word


def split_words(text: str) -> list[str]:
    """Lowercase the text and split it into plain words."""
    return WORD_PATTERN.findall(text.lower())


def remove_negated_words(text: str) -> str:
    """Drop the words that follow a negation, so "not overweight" does not match "overweight"."""
    kept_words = []
    words_left_to_skip = 0
    for word in split_words(text):
        if word in NEGATION_WORDS:
            words_left_to_skip = NEGATION_REACH
            continue
        if words_left_to_skip > 0:
            words_left_to_skip -= 1
            continue
        kept_words.append(word)
    return " ".join(kept_words)


def tokenize(text: str) -> list[str]:
    """Turn text into stemmed search terms with the stop words removed."""
    return [stem(word) for word in split_words(text) if word not in STOP_WORDS]


@dataclass
class RetrievalHit:
    """One retrieved document with its score and the terms that matched."""

    document: GuideDocument
    similarity: float
    matched_terms: list[str]


class Retriever:
    """Ranks knowledge base documents against a request with TF-IDF and cosine similarity."""

    def __init__(self, documents: list[GuideDocument]) -> None:
        """Index the documents once so that each search is fast."""
        self.documents = documents
        document_term_counts = [Counter(tokenize(document.searchable_text)) for document in documents]

        # Document frequency: how many documents contain each term.
        document_frequency: Counter[str] = Counter()
        for term_counts in document_term_counts:
            document_frequency.update(term_counts.keys())

        # Rare terms get a higher weight than terms that appear in every guide.
        document_count = len(documents)
        self.inverse_document_frequency = {
            term: math.log((1 + document_count) / (1 + frequency)) + 1
            for term, frequency in document_frequency.items()
        }
        self.document_vectors = [self._weigh(term_counts) for term_counts in document_term_counts]

    def knows(self, word: str) -> bool:
        """True when the word, after stemming, appears anywhere in the knowledge base."""
        return stem(word.lower()) in self.inverse_document_frequency

    def _weigh(self, term_counts: Counter[str]) -> dict[str, float]:
        """Turn raw term counts into a TF-IDF vector."""
        total_terms = sum(term_counts.values())
        if total_terms == 0:
            return {}
        return {
            term: (count / total_terms) * self.inverse_document_frequency.get(term, 0.0)
            for term, count in term_counts.items()
        }

    @staticmethod
    def _cosine_similarity(first_vector: dict[str, float], second_vector: dict[str, float]) -> float:
        """Cosine similarity between two sparse vectors, from 0 (unrelated) to 1 (same)."""
        shared_terms = set(first_vector) & set(second_vector)
        if not shared_terms:
            return 0.0
        dot_product = sum(first_vector[term] * second_vector[term] for term in shared_terms)
        first_length = math.sqrt(sum(weight * weight for weight in first_vector.values()))
        second_length = math.sqrt(sum(weight * weight for weight in second_vector.values()))
        if first_length == 0 or second_length == 0:
            return 0.0
        return dot_product / (first_length * second_length)

    def search(self, query: str, top_k: int = 8, minimum_similarity: float = 0.02) -> list[RetrievalHit]:
        """Return up to `top_k` documents that match the query, best first."""
        query_vector = self._weigh(Counter(tokenize(query)))
        # Remember the word the owner typed for each stem, so matches can be shown in their words.
        typed_word_for_stem = {stem(word): word for word in split_words(query) if word not in STOP_WORDS}
        hits = []
        for document, document_vector in zip(self.documents, self.document_vectors):
            similarity = self._cosine_similarity(query_vector, document_vector)
            if similarity >= minimum_similarity:
                shared_stems = set(query_vector) & set(document_vector)
                matched_terms = sorted(typed_word_for_stem[shared_stem] for shared_stem in shared_stems)
                hits.append(RetrievalHit(document, round(similarity, 3), matched_terms))
        # Sorting by id as a tie-breaker keeps the order the same on every run.
        hits.sort(key=lambda hit: (-hit.similarity, hit.document.doc_id))
        return hits[:top_k]
