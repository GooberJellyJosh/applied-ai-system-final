"""Request parser for the care advisor.

Reads a plain-English request and pulls out the facts the planner needs:
which pet, what species and age, how much care time the owner has, which day
to plan, and when the owner is out of the house.

Every fact records the wording it came from, so the answer can show the
owner how the request was read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from src.guardrails import clamp_age_months, clamp_care_minutes
from src.pawpal_system import Owner, Pet
from src.retriever import remove_negated_words

# Life stage names used by the routine guides.
YOUNG = "young"
ADULT = "adult"
SENIOR = "senior"
ALL_LIFE_STAGES = (YOUNG, ADULT, SENIOR)

# Age limits in months: below the first number a pet is young, at or above the second it is senior.
LIFE_STAGE_LIMITS_MONTHS = {
    "dog": (12, 8 * 12),
    "cat": (12, 11 * 12),
    "rabbit": (6, 6 * 12),
}

# Words and breeds that name each supported species.
SPECIES_WORDS = {
    "dog": [
        "dog", "dogs", "puppy", "puppies", "pup", "doggo", "canine", "labrador", "lab", "retriever", "poodle",
        "golden retriever", "border collie", "french bulldog", "shih tzu",
        "husky", "beagle", "terrier", "bulldog", "chihuahua", "dachshund", "german shepherd", "corgi", "pug",
    ],
    "cat": ["cat", "cats", "kitten", "kittens", "kitty", "feline", "tabby", "siamese", "persian", "maine coon"],
    "rabbit": ["rabbit", "rabbits", "bunny", "bunnies"],
}

# Animals the guides do not cover. Naming one gets a clear "not supported" answer.
UNSUPPORTED_SPECIES_WORDS = [
    "hamster", "guinea pig", "gerbil", "mouse", "rat", "bird", "parrot", "parakeet", "budgie", "cockatiel",
    "fish", "goldfish", "snake", "lizard", "gecko", "iguana", "turtle", "tortoise", "ferret", "horse", "pony",
    "chicken", "hedgehog", "frog", "chinchilla",
]

# Words that state a life stage without giving an age.
YOUNG_WORDS = ["puppy", "puppies", "pup", "kitten", "kittens", "baby", "young"]
SENIOR_WORDS = ["senior", "elderly", "geriatric", "older", "aging", "ageing"]
ADULT_WORDS = ["adult", "grown"]

# The word to add to the search for each life stage, so the matching routine guide ranks first.
LIFE_STAGE_SEARCH_WORDS = {
    ("dog", YOUNG): "puppy",
    ("cat", YOUNG): "kitten",
}

# Small numbers written as words, as in "four month old" or "an hour".
NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "eighteen": 18, "twenty": 20,
}
# The leading \b stops the "ten" inside "kitten" from being read as a number.
NUMBER_PATTERN = r"\b(\d+(?:\.\d+)?|" + "|".join(NUMBER_WORDS) + r")"

# Capitalized words that are never a pet's name.
NOT_NAMES = {
    "Plan", "Today", "Tomorrow", "Tonight", "Please", "What", "How", "Can", "Could", "Make", "Build",
    "Create", "Give", "Help", "It", "She", "He", "We", "They", "My", "Our", "The", "This", "That", "And",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "Pawpal", "Also", "Is",
    "Schedule", "Organize", "Sort", "Set", "Need", "Show", "Tell", "Here", "There", "Walk", "Feed",
}

# Words that suggest the owner is talking about being out of the house.
AWAY_WORDS = ["work", "working", "office", "job", "shift", "away", "out", "gone", "school", "commute"]

# Ordinary request words that carry no care information and are never reported as unrecognized.
GENERAL_REQUEST_WORDS = frozenset(
    """
    plan plans planning schedule today tomorrow tonight new give make build create help show tell
    think want wants like look looks lately recently really pretty sure only free time times
    day days hour hours hrs minute minutes min mins week weeks month months year years old pet pets
    get got take takes should could would let lets know good best right
    """.split()
)

# Activities that a number of minutes can describe without being the owner's time budget.
TASK_NOUNS = "walk|walks|run|jog|play|session|sessions|nap|break|breaks|meal|meals"


@dataclass
class ParsedRequest:
    """Everything the parser understood from one request."""

    original_text: str
    plan_date: date
    retrieval_query: str = ""  # the text sent to the retriever
    pet_name: str | None = None
    species: str | None = None
    life_stage: str | None = None
    life_stage_was_assumed: bool = False
    age_months: int | None = None
    care_minutes: int | None = None
    owner_away_window: tuple[str, str] | None = None  # ("09:00", "17:00")
    unsupported_species: str | None = None
    saved_pet: Pet | None = None
    mentions_several_pets: bool = False  # only the first pet is planned for
    unrecognized_words: list[str] = field(default_factory=list)  # words nothing in the system understood
    evidence: dict[str, str] = field(default_factory=dict)  # fact -> the wording behind it
    warnings: list[str] = field(default_factory=list)


def _whole_word_pattern(phrases: list[str]) -> re.Pattern:
    """Compile a pattern that matches any of the phrases as whole words, longest first."""
    ordered_phrases = sorted(phrases, key=len, reverse=True)
    return re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(phrase) for phrase in ordered_phrases) + r")(?![a-z])")


def _number_value(number_text: str) -> float:
    """Convert "4", "1.5" or "four" to a number."""
    return float(NUMBER_WORDS.get(number_text, number_text))


def find_species_mentions(lowered_text: str) -> list[tuple[int, str, str]]:
    """Return (position, species, wording) for every supported species named, in order."""
    mentions = []
    for species, species_words in SPECIES_WORDS.items():
        for match in _whole_word_pattern(species_words).finditer(lowered_text):
            mentions.append((match.start(), species, match.group(0)))
    return sorted(mentions)


def find_unsupported_species(lowered_text: str) -> str | None:
    """Return the first animal named that the guides do not cover, or None."""
    match = _whole_word_pattern(UNSUPPORTED_SPECIES_WORDS).search(lowered_text)
    return match.group(0) if match else None


def find_age_months(lowered_text: str) -> tuple[int, str] | None:
    """Return (age in months, wording) if the request states the pet's age."""
    age_patterns = [
        # "4 month old", "four-month-old", "3 years old"
        rf"{NUMBER_PATTERN}[\s-]*(week|month|year|yr)s?[\s-]*old",
        # "is 4 months", "is two years"
        rf"\bis\s+{NUMBER_PATTERN}\s+(week|month|year|yr)s?\b",
    ]
    for age_pattern in age_patterns:
        match = re.search(age_pattern, lowered_text)
        if match:
            amount, unit = _number_value(match.group(1)), match.group(2)
            if unit == "week":
                months = max(1, round(amount / 4))
            elif unit == "month":
                months = round(amount)
            else:
                months = round(amount * 12)
            return months, match.group(0)

    # "7 yo", "aged 7", "age 7": years without the word "old".
    years_match = re.search(r"\b(\d+)\s*(?:yo|y/o)\b|\baged?\s+(\d+)\b", lowered_text)
    if years_match:
        years = int(years_match.group(1) or years_match.group(2))
        return years * 12, years_match.group(0)
    return None


def find_life_stage_word(lowered_text: str) -> tuple[str, str] | None:
    """Return (life stage, wording) when a word such as "puppy" or "senior" appears."""
    for life_stage, stage_words in ((YOUNG, YOUNG_WORDS), (SENIOR, SENIOR_WORDS), (ADULT, ADULT_WORDS)):
        match = _whole_word_pattern(stage_words).search(lowered_text)
        if match:
            return life_stage, match.group(0)
    # "old" only means senior when it describes the pet, not in "4 month old".
    old_pet_match = re.search(r"(?<![a-z])old\s+(?:dog|cat|rabbit|bunny|boy|girl|guy|lady|man)(?![a-z])", lowered_text)
    if old_pet_match:
        return SENIOR, old_pet_match.group(0)
    return None


def life_stage_for_age(species: str, age_months: int) -> str:
    """Work out the life stage from the species and age."""
    young_limit, senior_limit = LIFE_STAGE_LIMITS_MONTHS[species]
    if age_months < young_limit:
        return YOUNG
    if age_months >= senior_limit:
        return SENIOR
    return ADULT


def find_care_minutes(lowered_text: str) -> tuple[int, str] | None:
    """Return (minutes, wording) if the request says how much care time the owner has."""
    total_minutes = 0.0
    wording_found = []

    # Hours: "2 hours", "an hour", "1.5 hrs", "an hour and a half", "half an hour".
    for match in re.finditer(rf"(half\s+an?\s+|{NUMBER_PATTERN}\s*-?\s*)(?:hours?|hrs?)\b(\s+and\s+a\s+half)?", lowered_text):
        if match.group(1).startswith("half"):
            total_minutes += 30
        else:
            total_minutes += _number_value(match.group(2)) * 60
        if match.group(3):
            total_minutes += 30
        wording_found.append(match.group(0).strip())

    # Minutes: "90 minutes", "45 min". "a 30 minute walk" describes a task, not the budget.
    for match in re.finditer(rf"(\d+)\s*-?\s*(?:minutes?|mins?)\b(?!\s+(?:{TASK_NOUNS})\b)", lowered_text):
        total_minutes += int(match.group(1))
        wording_found.append(match.group(0).strip())

    if not wording_found:
        return None
    return round(total_minutes), " and ".join(wording_found)


def find_plan_date(lowered_text: str, today: date) -> tuple[date, str]:
    """Return (day to plan, explanation). The default is today."""
    if "day after tomorrow" in lowered_text:
        return today + timedelta(days=2), 'you said "day after tomorrow"'
    if re.search(r"\btomorrow\b", lowered_text):
        return today + timedelta(days=1), 'you said "tomorrow"'
    if re.search(r"\b(?:today|tonight)\b", lowered_text):
        return today, 'you said "today"'
    return today, "no day was mentioned, so I assumed today"


def find_saved_pets(lowered_text: str, household_owner: Owner | None) -> list[Pet]:
    """Return the saved pets whose names appear in the request, in the order they appear."""
    if household_owner is None:
        return []
    found = []
    for pet in household_owner.pets:
        match = re.search(rf"(?<![a-z]){re.escape(pet.name.lower())}(?![a-z])", lowered_text)
        if match:
            found.append((match.start(), pet))
    return [pet for _, pet in sorted(found, key=lambda position_and_pet: position_and_pet[0])]


def find_new_pet_name(original_text: str) -> str | None:
    """Return a capitalized pet name from wording such as "for Biscuit" or "my dog Rex"."""
    all_species_words = [word for words in SPECIES_WORDS.values() for word in words]
    species_alternatives = "|".join(re.escape(word) for word in sorted(all_species_words, key=len, reverse=True))
    name_patterns = [
        r"\b(?:for|named|called)\s+([A-Z][a-z]{1,14})\b",  # "for Biscuit", "named Rex"
        rf"\b(?i:{species_alternatives})\s*,?\s+([A-Z][a-z]{{1,14}})\b",  # "my dog Rex"
        r"\b([A-Z][a-z]{1,14})\s+is\s+(?:a|an|my|our)\b",  # "Rex is my dog", "Rex is a puppy"
        r"\b([A-Z][a-z]{1,14}),\s+(?:my|our)\b",  # "Rex, my dog"
        r"\b([A-Z][a-z]{1,14})'s\b",  # "Rex's day"
    ]
    for name_pattern in name_patterns:
        for match in re.finditer(name_pattern, original_text):
            candidate_name = match.group(1)
            if candidate_name not in NOT_NAMES:
                return candidate_name
    return None


def _to_clock_time(hour: int, minutes: int) -> str:
    """Format an hour and minute as "HH:MM"."""
    return f"{hour:02d}:{minutes:02d}"


def find_away_window(lowered_text: str) -> tuple[tuple[str, str], str] | None:
    """Return ((start, end), wording) when the request gives the hours the owner is out.

    Only looked for when the request also talks about work or being away, so
    that "2 to 3 walks" is not read as a time range.
    """
    if not _whole_word_pattern(AWAY_WORDS).search(lowered_text):
        return None
    range_match = re.search(
        r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:to|until|till|-)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
        lowered_text,
    )
    if not range_match:
        return None
    start_hour, start_minutes = int(range_match.group(1)), int(range_match.group(2) or 0)
    end_hour, end_minutes = int(range_match.group(4)), int(range_match.group(5) or 0)
    start_period, end_period = range_match.group(3), range_match.group(6)

    # Apply am/pm when it was written.
    if start_period == "pm" and start_hour < 12:
        start_hour += 12
    if end_period == "pm" and end_hour < 12:
        end_hour += 12
    # "9 to 5" with no am/pm: an end hour at or before the start must be in the afternoon.
    if end_period is None and end_hour <= start_hour and end_hour < 12:
        end_hour += 12

    is_valid_range = 0 <= start_hour < end_hour <= 23 and start_minutes < 60 and end_minutes < 60
    if not is_valid_range:
        return None
    window = (_to_clock_time(start_hour, start_minutes), _to_clock_time(end_hour, end_minutes))
    return window, range_match.group(0)


def words_the_parser_understands(parsed: ParsedRequest) -> set[str]:
    """Every single word the parser can make use of, including this request's pet name."""
    understood = set(GENERAL_REQUEST_WORDS) | set(NUMBER_WORDS) | set(AWAY_WORDS)
    understood.update(YOUNG_WORDS + SENIOR_WORDS + ADULT_WORDS)
    for phrases in list(SPECIES_WORDS.values()) + [UNSUPPORTED_SPECIES_WORDS]:
        for phrase in phrases:
            understood.update(phrase.split())
    if parsed.pet_name:
        understood.add(parsed.pet_name.lower())
    return understood


def parse_request(request_text: str, today: date, household_owner: Owner | None = None) -> ParsedRequest:
    """Read a cleaned request and return everything that was understood."""
    lowered_text = request_text.lower()
    plan_date, date_evidence = find_plan_date(lowered_text, today)
    parsed = ParsedRequest(original_text=request_text, plan_date=plan_date)
    parsed.evidence["day"] = date_evidence

    # --- Which pet -------------------------------------------------------
    saved_pets = find_saved_pets(lowered_text, household_owner)
    species_mentions = find_species_mentions(lowered_text)
    if saved_pets:
        # A saved pet's profile supplies its species and age.
        parsed.saved_pet = saved_pets[0]
        parsed.pet_name = parsed.saved_pet.name
        parsed.species = parsed.saved_pet.species
        parsed.evidence["pet"] = f"{parsed.saved_pet.name} is one of your saved pets"
        if len(saved_pets) > 1:
            parsed.mentions_several_pets = True
            other_names = ", ".join(pet.name for pet in saved_pets[1:])
            parsed.warnings.append(
                f"You mentioned more than one pet. I planned for {parsed.pet_name} only; ask separately for {other_names}."
            )
    elif species_mentions:
        _, parsed.species, species_wording = species_mentions[0]
        parsed.pet_name = find_new_pet_name(request_text)
        parsed.evidence["pet"] = f'you said "{species_wording}"'
        other_species = sorted({species for _, species, _ in species_mentions} - {parsed.species})
        if other_species:
            parsed.mentions_several_pets = True
            parsed.warnings.append(
                f"You mentioned more than one kind of pet. I planned for the {parsed.species} only; "
                f"ask separately for the {' and the '.join(other_species)}."
            )
    else:
        parsed.unsupported_species = find_unsupported_species(lowered_text)

    # --- Age and life stage ---------------------------------------------
    stated_age = find_age_months(lowered_text)
    stage_word = find_life_stage_word(lowered_text)
    if stated_age:
        parsed.age_months, age_warning = clamp_age_months(stated_age[0])
        parsed.evidence["age"] = f'you said "{stated_age[1]}"'
        if age_warning:
            parsed.warnings.append(age_warning)
    elif parsed.saved_pet is not None and parsed.saved_pet.age > 0:
        parsed.age_months = parsed.saved_pet.age * 12
        parsed.evidence["age"] = f"{parsed.saved_pet.name}'s saved age is {parsed.saved_pet.age}"

    if parsed.species in LIFE_STAGE_LIMITS_MONTHS:
        if parsed.age_months is not None:
            parsed.life_stage = life_stage_for_age(parsed.species, parsed.age_months)
        elif stage_word:
            parsed.life_stage = stage_word[0]
            parsed.evidence["age"] = f'you said "{stage_word[1]}"'
        else:
            # With no age at all, the adult routine is the safest starting point.
            parsed.life_stage = ADULT
            parsed.life_stage_was_assumed = True
            parsed.evidence["age"] = "no age was given, so I assumed an adult"

    # --- Care time -------------------------------------------------------
    stated_minutes = find_care_minutes(lowered_text)
    if stated_minutes:
        parsed.care_minutes, minutes_warning = clamp_care_minutes(stated_minutes[0])
        parsed.evidence["care time"] = f'you said "{stated_minutes[1]}"'
        if minutes_warning:
            parsed.warnings.append(minutes_warning)

    # --- Hours the owner is out -----------------------------------------
    away_window = find_away_window(lowered_text)
    if away_window:
        parsed.owner_away_window = away_window[0]
        parsed.evidence["away"] = f'you said "{away_window[1]}"'

    # --- Search text ------------------------------------------------------
    # Negated words are removed, then the species and life stage are added so
    # the routine guide written for this pet ranks first.
    search_terms = [remove_negated_words(request_text)]
    if parsed.species:
        search_terms.append(parsed.species)
        search_terms.append(LIFE_STAGE_SEARCH_WORDS.get((parsed.species, parsed.life_stage), parsed.life_stage or ""))
    parsed.retrieval_query = " ".join(term for term in search_terms if term)
    return parsed
