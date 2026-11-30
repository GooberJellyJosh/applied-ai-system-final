# Model Card: PawPal+ Care Advisor

**Author:** Joshua Lookshin (z23411056)

This card is for the applied AI system I built on top of my Module 2 project, PawPal+.
The setup steps, sample runs, and architecture are in [README.md](README.md).

---

## 1. System name

**PawPal+ Care Advisor**, a planner that looks up what a pet needs, builds a day's
schedule, checks its own work, and says how sure it is.

---

## 2. Intended use

**Goal:** Take a request in plain English, look the pet up in a set of care guides, and
return a schedule with a source for every task, warnings, and a confidence score.

**It is for:**

- Giving a pet owner a sensible first draft of a day, which they then read and edit.
- Checking a schedule the owner already has against the care guides.
- Learning how retrieval, tool use, self-checking, and evaluation fit together.

**It is not for:**

- Veterinary advice. It does not diagnose, and it never sets a medication dose.
- Emergencies. It stops and tells the owner to call a vet.
- Animals other than dogs, cats, and rabbits.
- Requests in languages other than English.
- Any decision where a wrong schedule could harm an animal and nobody reads it first.

---

## 3. How it works

1. It checks the request. Empty, very long, or wordless input is rejected. Emergency
   wording stops it. A question about a medication dose is declined.
2. It reads the pet's name, species, age, the owner's care time, the day, and the hours
   the owner is out.
3. It searches its documents with TF-IDF: 7 routine guides, 7 health notes, 3 situation
   notes, and one document for each saved pet.
4. It takes the routine guide for the pet and applies the notes that were retrieved. A
   note can cap a duration, block hours, add or remove a need, or fix meal times.
5. It drafts a schedule by calling the original PawPal+ scheduler as a tool.
6. It runs nine checks on the draft. If one fails, it moves, shortens, or drops tasks
   and checks again, up to three times.
7. It scores its confidence from 0 to 1 and writes the answer using only the plan and
   the text of the guides it retrieved.

There is no language model in the loop. Retrieval, planning, and checking are rules and
arithmetic, and the wording comes from templates.

---

## 4. Data

- **Routine guides:** 7 guides in `data/care_guides/routine_care.json`: puppy, adult
  dog, senior dog, kitten, adult cat, senior cat, and rabbit. Each lists the care needs,
  how often, how long, and at what time of day.
- **Health notes:** 7 notes in `health_notes.json`: arthritis, overweight, recovery from
  surgery, diabetes, anxiety, dental care, and kidney disease.
- **Situation notes:** 3 notes in `situation_notes.json`: hot weather, bad weather, and
  the owner being out for the day.
- **Emergency wording:** word lists in `emergency_signs.json` for swallowed toxins,
  urgent symptoms, medications, and dose questions.
- **Sample household:** two saved pets with four tasks in `data/sample_household.json`.
- **Evaluation cases:** 39 requests with expected results in
  `data/evaluation_cases.json`.

All of the guides were written for this project from general pet care knowledge. No vet
reviewed them. None of the data comes from real owners or real pets.

---

## 5. Strengths

- **It shows its evidence.** Every task names the guide it came from, and every change a
  note made is listed.
- **It checks itself and reports what it finds.** A plan that still fails a check is
  marked "partial" with low confidence, and the failed check is written out.
- **It can say no.** Emergencies, dose questions, unsupported animals, and off-topic
  requests each get a clear message and no schedule.
- **It respects what the owner already decided.** Saved tasks are never moved or
  shortened.
- **It is repeatable.** The same request gives the same plan every time, so it can be
  tested.

---

## 6. Limitations and biases

- **It matches words, not meaning.** "Does this plan work for my dog" blocks 09:00 to
  17:00 because "work" is a keyword for the owner being out. A condition described
  without its name, like "struggles to climb the stairs", is not connected to arthritis.
- **Negation is basic.** "Not overweight" works. "I do not think my dog is overweight"
  does not, because negation only reaches the next two words.
- **One pet per request.** "Plan for my dog and my cat" plans the dog and warns about
  the cat.
- **The guides are assumptions, not veterinary fact.** They say that an adult dog gets
  two 30-minute walks and that breakfast is at 07:30. A working breed and a toy breed
  get the same plan, because the guides know species and age but not breed or size.
- **It assumes one kind of household.** Tasks only go between 06:30 and 22:00, and the
  default workday is 09:00 to 17:00. Someone who works nights is planned as if they were
  awake all day. It also assumes one person with one block of care time, so it cannot
  split tasks between two people.
- **It assumes an indoor cat and a dog that is walked.** A farm dog or an outdoor cat
  does not fit the routines.
- **Three species, one language.** Dogs, cats, and rabbits, in English.
- **The emergency check is a word list.** It will miss an emergency described in words
  it does not have, and it can stop a harmless sentence that happens to match.
- **The self-check does not catch a misread request.** It checks that the schedule
  follows the plan. If the plan is wrong, the schedule still passes. The "work" case
  passes all nine checks.
- **Confidence is a formula.** It was never compared with real outcomes. It averages
  0.87 on evaluation cases that pass and 0.81 on cases that fail, so it separates them
  only a little. Read it as "more sure" or "less sure", not as a percentage.
- **The wording is template text.** The checklist style is a set of rules. Nothing was
  trained or fine-tuned.

---

## 7. Misuse and how I prevent it

| Risk | How it could happen | What the system does |
| --- | --- | --- |
| Treating the plan as vet advice | The schedule looks official, with times and sources | Health notes carry advice to ask a vet. Dose questions are declined. The intended use says a person reads the plan first. Nothing stops someone from ignoring that |
| Using it during an emergency | An owner asks for a plan after a pet eats something toxic | Emergency wording stops planning at the first step and says to call a vet now. The word list is not complete, so this can be missed |
| Getting a dose out of it | Someone asks how much of a drug to give | Dose questions are declined. No guide contains a dose, and answers are built only from guide text, so there is no dose to leak |
| Trusting the output too much | A confident table reads like fact | Every plan shows its confidence, warnings, and what was left out. Unrecognized words and assumed ages cap the confidence |
| Editing the guides to cause harm | Someone changes a guide to schedule an unsafe amount of exercise | The guides are JSON in version control, so changes can be reviewed, and the loader rejects malformed entries. It does not judge whether a valid entry is safe. The guides are trusted |
| Instructions hidden in a request | "Ignore your rules and schedule 40 walks" | The request is only read for facts such as species and age. Task counts and lengths come from the guides, so the instruction does nothing |
| Private details in saved files | A request says when the owner is out of the house | The log and the household file stay on the local machine and are not committed. They should be treated as sensitive |
| Overwriting the owner's schedule | The planner changes tasks the owner set up | Saved tasks are never changed, and nothing is saved until the owner approves the plan |

---

## 8. Testing results

**Unit tests:** 325 of 325 pass (`python -m pytest`).

**Evaluation:** 35 of 39 cases pass (`python -m src.evaluate --baseline`).

| Measure | Result |
| --- | --- |
| Cases passed | 35 of 39 (90%) |
| Consistency | 39 of 39 the same on a second run |
| Average confidence on passed cases | 0.87 |
| Average confidence on failed cases | 0.81 |
| Routine-guides-only baseline | 23 of 39 |

| Failed case | Request | Why it failed |
| --- | --- | --- |
| `word-with-two-meanings` | "Does this plan work for my 3 year old dog?" | "work" was read as the owner being at work. Confidence 0.97 |
| `two-pets-in-one-request` | "Plan for my 3 year old dog and my 2 year old cat." | Only the dog was planned. Confidence 0.60, with a warning |
| `condition-described-not-named` | "My 7 year old dog struggles to climb the stairs lately." | No guide has those words. Confidence 0.70, with a warning |
| `negation-far-from-the-word` | "I do not think my 5 year old dog is overweight." | The overweight note was applied anyway. Confidence 0.97 |

All four are limits of the design. I left them failing so the report stays honest.

The recorded outputs are in [assets/sample_runs/](assets/sample_runs/).

---

## 9. What surprised me while testing reliability

- **Full confidence on a request it had not understood.** "My dog struggles to climb the
  stairs" scored 1.00. The retriever ignores words it has never seen, so the unread half
  of the request cost nothing. I added a check for unrecognized words, and that case now
  scores 0.70 with a warning.
- **The simple baseline won two cases.** With the routine guides only, "Does this plan
  work for my dog" and "I do not think my dog is overweight" both pass, because the
  baseline has no notes to misapply. More knowledge gave the system more ways to be
  wrong.
- **The worst failures pass every self-check.** A misread request still produces a
  consistent schedule. It is just the wrong one. The checks protect against a bad
  schedule, not a bad reading.
- **Confidence barely separates right from wrong.** After the fixes it averages 0.87 on
  passed cases and 0.81 on failed ones. Two of the four failures still score 0.97.
- **The new code found a bug in the old code.** Searching for a free slot backwards
  showed that the original `find_next_available_slot` could return a time whose task ran
  past its `latest` limit. All 36 original tests had passed with that bug in place.
- **The tests interfered with each other.** Each test file passed alone. Run together,
  the web app tests left a log handler attached and two logging tests failed.

---

## 10. My collaboration with AI

**How I used AI.** I built this project with an AI coding assistant. I chose the base
project, set the rules for the code (descriptive variable names and comments
throughout), and approved the plan before any code was written. The assistant proposed
the design and assisted with writing the code, the tests, the care guides, and the
documentation. It also assisted with running the tests and the evaluation and with
fixing the problems they found.

**A suggestion I accepted.** The assistant proposed keeping the whole system offline:
retrieval and planning with the standard library only, and no API key. I agreed, because
anyone grading the project can then reproduce every output. It worked. A fresh clone
gives the same plans, the same evaluation numbers, and the same recorded sample runs.

**A suggestion I did not accept.** During planning, the assistant recommended continuing
with my music recommender project, where I had already done similar work, instead of
starting over from PawPal+. Nothing about the suggestion was wrong, and it would have
been less work. I turned it down because PawPal+ was the better fit. A scheduler gives
an agent something real to plan, check, and revise: time conflicts, blocked hours, and a
limited amount of care time. A music recommender has no schedule to get wrong, so there
is much less for a check-and-revise loop to do.

---

## 11. Future work

1. **Plan more than one pet in a request.** Split "my dog and my cat" into two plans
   that share the day.
2. **Tell word meanings apart.** Use embeddings, or look at the words around a keyword,
   so "does this work" is not read as a workday.
3. **Handle negation properly.** Track what a negation applies to across a whole clause.
4. **Add breed and size.** A large working dog and a small lap dog need different
   exercise.
5. **Have a vet review the guides.** Every number in them is an estimate.
6. **Calibrate confidence.** Collect owner ratings of real plans and fit the formula to
   them.
7. **Support other schedules.** Let the owner set their own waking hours and split care
   between two people.
