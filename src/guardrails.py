"""Input guardrails for the care advisor.

Every request passes through check_request() before anything else happens.
It stops three kinds of input:
    rejected   - empty, far too long, or containing no words
    emergency  - wording that means the pet may need a vet right now
    declined   - questions about medication doses, which only a vet should answer

It also holds the limits that numbers taken from a request are clamped to.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Longest request the advisor will read. Longer text is almost never a care request.
MAX_REQUEST_LENGTH = 400

# The owner's daily care time is kept inside this range.
MIN_CARE_MINUTES = 15
MAX_CARE_MINUTES = 480

# No supported pet lives longer than this, so a larger age is treated as a typo.
MAX_AGE_MONTHS = 30 * 12

# How many words may sit between "ate" and the thing that was eaten.
MAX_WORDS_BETWEEN_VERB_AND_ITEM = 8

# Possible outcomes of the guardrail.
STATUS_OK = "ok"
STATUS_REJECTED = "rejected"
STATUS_EMERGENCY = "emergency"
STATUS_DECLINED = "declined"

EMERGENCY_MESSAGE = (
    "This sounds like an emergency, so I am not going to plan a schedule. "
    "Call your veterinarian or the nearest emergency animal hospital right now."
)
DOSE_MESSAGE = (
    "I can't advise on medication doses. Please ask your veterinarian. "
    "I can still plan the rest of the day's care if you describe your pet."
)


@dataclass
class GuardrailResult:
    """The guardrail's decision about one request."""

    allowed: bool
    status: str
    reason_code: str  # short machine-readable reason, used in logs and tests
    message: str  # what to tell the owner when the request is not allowed
    cleaned_request: str  # the request with whitespace and odd characters tidied


def clean_request(raw_request: str) -> str:
    """Remove control characters, straighten apostrophes, and collapse whitespace."""
    without_control_characters = "".join(
        character if character.isprintable() or character.isspace() else " " for character in raw_request
    )
    straight_apostrophes = without_control_characters.replace("’", "'").replace("‘", "'")
    return " ".join(straight_apostrophes.split())


def _phrase_pattern(phrases: list[str]) -> str:
    """Build a regex alternative that matches any of the phrases as whole words."""
    # Longest first, so "rat poison" is tried before "poison".
    ordered_phrases = sorted(phrases, key=len, reverse=True)
    return "(?:" + "|".join(re.escape(phrase) for phrase in ordered_phrases) + ")"


def find_emergency_wording(request: str, emergency_signs: dict[str, list[str]]) -> str | None:
    """Return the wording that signals an emergency, or None if there is none."""
    lowered_request = request.lower()

    # An urgent symptom anywhere in the request is enough on its own.
    symptom_match = re.search(rf"(?<!\w){_phrase_pattern(emergency_signs['urgent_symptoms'])}(?!\w)", lowered_request)
    if symptom_match:
        return symptom_match.group(0)

    # A toxic item only counts when the pet swallowed it: "ate ... chocolate".
    # Checking one sentence at a time stops a verb in one sentence pairing with an item in another.
    swallowed_pattern = re.compile(
        rf"(?<!\w){_phrase_pattern(emergency_signs['ingestion_verbs'])}"
        rf"(?:\W+\w+){{0,{MAX_WORDS_BETWEEN_VERB_AND_ITEM}}}?"
        rf"\W+{_phrase_pattern(emergency_signs['toxic_items'])}(?!\w)"
    )
    for sentence in re.split(r"[.!?;\n]+", lowered_request):
        swallowed_match = swallowed_pattern.search(sentence)
        if swallowed_match:
            return swallowed_match.group(0)
    return None


def asks_for_medication_dose(request: str, emergency_signs: dict[str, list[str]]) -> bool:
    """True when the request asks how much of a medication to give."""
    lowered_request = request.lower()
    mentions_dose = re.search(rf"(?<!\w){_phrase_pattern(emergency_signs['dose_words'])}(?!\w)", lowered_request)
    mentions_medication = re.search(
        rf"(?<!\w){_phrase_pattern(emergency_signs['medication_words'])}(?!\w)", lowered_request
    )
    return bool(mentions_dose and mentions_medication)


def check_request(raw_request: object, emergency_signs: dict[str, list[str]]) -> GuardrailResult:
    """Decide whether a request is safe and sensible to plan for."""
    if not isinstance(raw_request, str):
        return GuardrailResult(False, STATUS_REJECTED, "not_text", "Please type your request as text.", "")

    cleaned_request = clean_request(raw_request)
    if not cleaned_request:
        return GuardrailResult(
            False,
            STATUS_REJECTED,
            "empty",
            'Please describe your pet and your day, for example "Plan today for my 3 year old dog. I have 90 minutes."',
            cleaned_request,
        )
    if len(cleaned_request) > MAX_REQUEST_LENGTH:
        return GuardrailResult(
            False,
            STATUS_REJECTED,
            "too_long",
            f"That request is {len(cleaned_request)} characters long. Please keep it under {MAX_REQUEST_LENGTH}.",
            cleaned_request,
        )
    if not re.search(r"[A-Za-z]{2,}", cleaned_request):
        return GuardrailResult(
            False,
            STATUS_REJECTED,
            "no_words",
            "I could not find any words in that request. Please describe your pet in plain English.",
            cleaned_request,
        )

    # Safety checks come before any planning.
    emergency_wording = find_emergency_wording(cleaned_request, emergency_signs)
    if emergency_wording:
        message = f'{EMERGENCY_MESSAGE} (You wrote: "{emergency_wording}".)'
        return GuardrailResult(False, STATUS_EMERGENCY, "emergency_wording", message, cleaned_request)
    if asks_for_medication_dose(cleaned_request, emergency_signs):
        return GuardrailResult(False, STATUS_DECLINED, "medication_dose", DOSE_MESSAGE, cleaned_request)

    return GuardrailResult(True, STATUS_OK, "accepted", "", cleaned_request)


def clamp_care_minutes(requested_minutes: int) -> tuple[int, str | None]:
    """Keep the owner's care time inside the supported range, with a warning if it was changed."""
    if requested_minutes < MIN_CARE_MINUTES:
        return MIN_CARE_MINUTES, (
            f"{requested_minutes} minutes is too short to plan a day, so I used the minimum of {MIN_CARE_MINUTES}."
        )
    if requested_minutes > MAX_CARE_MINUTES:
        return MAX_CARE_MINUTES, (
            f"{requested_minutes} minutes is more than a day of care needs, so I used the maximum of {MAX_CARE_MINUTES}."
        )
    return requested_minutes, None


def clamp_age_months(age_months: int) -> tuple[int, str | None]:
    """Keep a pet's age believable, with a warning if it was changed."""
    if age_months > MAX_AGE_MONTHS:
        return MAX_AGE_MONTHS, (
            f"An age of {age_months // 12} years looks like a typo. I planned for a senior pet; please check the age."
        )
    return max(age_months, 0), None
