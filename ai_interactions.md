# AI Interactions: Reasoning and Tool-Call Traces

This file shows the steps the PawPal+ care advisor takes to answer a request, and every
tool it calls along the way. Each trace below is copied from a recorded run in
[assets/sample_runs/](assets/sample_runs/). To see a trace yourself, add `--trace` to a
request, or `--full-trace` to list every tool call:

```bash
python -m src.main --ask "Plan tomorrow for my 4 month old puppy. I have 90 minutes." --trace
```

## How to read a trace

| Step | What it means |
| --- | --- |
| `GUARDRAIL` | The request was checked and either accepted or stopped |
| `PARSE` | The facts read from the request: pet, species, life stage, age, care time, day, away hours |
| `RETRIEVE` | The documents found in the knowledge base, with their similarity |
| `PLAN` | The care needs built from those documents, or the reason there is no plan |
| `ACT` | The first draft of the schedule, placed with scheduler tools |
| `CHECK` | How many of the nine self-checks passed, which failed, and any advisory notes |
| `REVISE` | What the advisor changed after a failed check, with the tool calls it made |
| `SCORE` | The confidence score and the four parts it is made of |
| `WRITE` | Which style the answer was written in |

## The tools the advisor can call

The advisor never edits the schedule directly. It calls these tools in
`src/scheduler_tools.py`, and each call is recorded with its arguments and its result.

| Tool | What it does | Built on |
| --- | --- | --- |
| `list_saved_tasks` | Lists the tasks the owner already saved for the day | the saved household |
| `add_task` | Adds one occurrence of a care need at the time its guide prefers | `Pet.add_task` |
| `detect_conflicts` | Finds every pair of overlapping tasks | `Scheduler.detect_conflicts` |
| `find_free_slot` | Finds the earliest free start in a time range | `Scheduler.find_next_available_slot` |
| `find_latest_free_slot` | Finds the latest free start in a time range | new in this project |
| `move_task` | Moves a task to a new start time | new in this project |
| `shorten_task` | Shortens a task, never below its guide's minimum | new in this project |
| `drop_task` | Removes a task that cannot be placed anywhere acceptable | new in this project |
| `build_daily_plan` | Fits the day into the owner's care time, highest priority first | `Scheduler.generate_daily_plan` |

## How the advisor decides what to do

After each check, the advisor picks a fix for each check that failed:

| Failed check | Fix |
| --- | --- |
| `no_time_conflicts` | Move the lower-priority task of each overlapping pair to the nearest free slot. Saved tasks and fixed-time tasks are never moved |
| `outside_blocked_hours` | Move the task out of the blocked hours, to whichever side is closer |
| `inside_day_hours` | Move the task back inside 06:30 to 22:00 |
| `session_limits_respected` | Shorten the task to its guide's limit |
| `essential_care_fits` or care left out for time | First shorten low and medium priority tasks. If essential tasks still do not fit, shorten high priority tasks, sharing the cut between them |

A move is only accepted if the new time is within four hours of the time the guide
prefers and at least 90 minutes away from another occurrence of the same care. If no
slot meets both, the task is dropped and reported. The loop stops when every required
check passes, when no fix applies, or after three revisions.

## Trace 1: two revisions to fit the care time

A 4-month-old puppy needs about 130 minutes of care and the owner has 90. The first
check fails because essential tasks do not fit. The first revision shortens an optional
task, which is not enough. The second shortens both walks by five minutes each, and the
check passes. From [01_puppy_tight_time.txt](assets/sample_runs/01_puppy_tight_time.txt).

```text
$ python -m src.main --date 2026-11-30 --ask "Plan tomorrow for Biscuit, my 4 month old puppy. I have 90 minutes." --trace
Request: Plan tomorrow for Biscuit, my 4 month old puppy. I have 90 minutes.
Status: planned   |   Confidence: 0.83 (high)   |   Style: standard

  ... (plan left out here; it is in the file linked above)

Trace:
  1. GUARDRAIL: request accepted
  2. PARSE: pet=Biscuit, species=dog, life_stage=young, age_months=4, care_minutes=90,
     day=2026-12-01
  3. RETRIEVE: routine:dog-young (0.30), routine:dog-adult (0.15), routine:dog-senior
     (0.13), routine:cat-young (0.03), routine:cat-senior (0.03)
  4. PLAN: 6 care needs (15 tasks) from routine:dog-young; care time 90 min; 1
     adjustment(s) from the guides
  5. ACT: drafted 15 task(s) at the times the guides prefer
       tools: list_saved_tasks x1, add_task x15, build_daily_plan x1
  6. CHECK: 8/9 checks passed (failed: essential_care_fits); notes:
     everything_fits_care_time: 6 task(s) left out
  7. REVISE: shortened 'Play and socialization' from 15 to 10 min to fit the care time
       tool: shorten_task('Play and socialization', from=15, to=10) -> the day was 40 min over the care time
       tool: build_daily_plan(care_minutes=90) -> 9 scheduled, 6 left out, 90/90 minutes used
  8. CHECK: 8/9 checks passed (failed: essential_care_fits); notes:
     everything_fits_care_time: 6 task(s) left out
  9. REVISE: shortened 'Morning walk' from 20 to 15 min to fit the care time; shortened
     'Evening walk' from 20 to 15 min to fit the care time
       tool: shorten_task('Morning walk', from=20, to=15) -> the day was 10 min over the care time
       tool: shorten_task('Evening walk', from=20, to=15) -> the day was 10 min over the care time
       tool: build_daily_plan(care_minutes=90) -> 11 scheduled, 4 left out, 90/90 minutes used
  10. CHECK: 9/9 checks passed; notes: everything_fits_care_time: 4 task(s) left out
  11. SCORE: confidence 0.83 (high) from {'request_understanding': 1.0,
     'retrieval_strength': 0.74, 'care_coverage': 0.82, 'checks_passed': 1.0}
  12. WRITE: summary written in the standard style
```

## Trace 2: every tool call, planning around saved tasks and work hours

Luna is a saved 12-year-old cat with two saved tasks, and another saved pet has a walk
and breakfast in the morning. The owner is out from 09:00 to 17:00. This run uses
`--full-trace`, so the first draft's tool calls are listed too. The advisor moves four
tasks, cannot find an acceptable slot for lunch, drops it, and reports the failed check
instead of hiding it. From
[09_full_tool_trace.txt](assets/sample_runs/09_full_tool_trace.txt).

```text
$ python -m src.main --date 2026-11-30 --household data/sample_household.json --ask "What does Luna need today? I work 9 to 5." --full-trace
Request: What does Luna need today? I work 9 to 5.
Status: partial   |   Confidence: 0.45 (low)   |   Style: standard

  ... (plan left out here; it is in the file linked above)

Trace:
  1. GUARDRAIL: request accepted
  2. PARSE: pet=Luna, species=cat, life_stage=senior, age_months=144, care_minutes=None,
     day=2026-11-30, away=09:00-17:00
  3. RETRIEVE: pet:luna (0.54), situation:workday (0.33), routine:cat-senior (0.25),
     routine:cat-adult (0.16), routine:dog-senior (0.08)
  4. PLAN: 6 care needs (9 tasks) from routine:cat-senior, pet:luna, situation:workday;
     care time 150 min; 1 adjustment(s) from the guides
  5. ACT: drafted 8 task(s) at the times the guides prefer; 1 saved task(s) already
     cover part of the routine
       tool: list_saved_tasks(day=2026-11-30) -> 07:15 Thyroid pill (Luna), 07:30 Morning walk (Mochi), 08:00 Breakfast (Mochi), 18:00 Evening play session (Luna)
       tool: add_task('Scoop litter box', time=07:00, minutes=5, priority=high) -> added
       tool: add_task('Scoop litter box', time=19:00, minutes=5, priority=high) -> added
       tool: add_task('Breakfast', time=07:30, minutes=5, priority=high) -> added
       tool: add_task('Lunch', time=12:30, minutes=5, priority=high) -> added
       tool: add_task('Dinner', time=18:00, minutes=5, priority=high) -> added
       tool: add_task('Fresh water', time=07:45, minutes=5, priority=medium) -> added
       tool: add_task('Brush coat', time=20:00, minutes=10, priority=medium) -> added
       tool: add_task('Comfort and appetite check', time=09:00, minutes=5, priority=low) -> added
       tool: build_daily_plan(care_minutes=150) -> 12 scheduled, 0 left out, 110/150 minutes used
  6. CHECK: 7/9 checks passed (failed: no_time_conflicts, outside_blocked_hours); notes:
     saved_schedule_is_clean: 'Evening play session' is 20 min, but the guide suggests
     at most 15
  7. REVISE: moved 'Breakfast' from 07:30 to 07:25 because it overlapped 'Morning walk';
     moved 'Fresh water' from 07:45 to 07:20 because it overlapped 'Morning walk'; moved
     'Dinner' from 18:00 to 17:55 because it overlapped 'Evening play session'; moved
     'Comfort and appetite check' from 09:00 to 08:55 because it was inside blocked
     hours 09:00-17:00 (nothing is scheduled while the owner is out); could not place
     'Lunch' (12:30) because it was inside blocked hours 09:00-17:00 (nothing is
     scheduled while the owner is out)
       tool: detect_conflicts(day=2026-11-30) -> 3 conflict(s)
       tool: find_free_slot(minutes=5, earliest=07:30, latest=09:00) -> 08:10
       tool: find_latest_free_slot(minutes=5, earliest=06:30, latest=07:30) -> 07:25
       tool: move_task('Breakfast', from=07:30, to=07:25) -> it overlapped 'Morning walk'
       tool: find_free_slot(minutes=5, earliest=07:45, latest=09:00) -> 08:10
       tool: find_latest_free_slot(minutes=5, earliest=06:30, latest=07:45) -> 07:20
       tool: move_task('Fresh water', from=07:45, to=07:20) -> it overlapped 'Morning walk'
       tool: find_free_slot(minutes=5, earliest=18:00, latest=22:00) -> 18:20
       tool: find_latest_free_slot(minutes=5, earliest=17:00, latest=18:00) -> 17:55
       tool: move_task('Dinner', from=18:00, to=17:55) -> it overlapped 'Evening play session'
       tool: find_free_slot(minutes=5, earliest=17:00, latest=22:00) -> 17:00
       tool: find_latest_free_slot(minutes=5, earliest=06:30, latest=09:00) -> 08:55
       tool: move_task('Comfort and appetite check', from=09:00, to=08:55) -> it was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out)
       tool: find_free_slot(minutes=5, earliest=17:00, latest=22:00) -> 17:00
       tool: find_latest_free_slot(minutes=5, earliest=06:30, latest=09:00) -> 08:50
       tool: drop_task('Lunch', time=12:30) -> no free time near 12:30: it was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out)
       tool: build_daily_plan(care_minutes=150) -> 11 scheduled, 0 left out, 105/150 minutes used
  8. CHECK: 8/9 checks passed (failed: essential_care_fits); notes:
     everything_fits_care_time: 1 task(s) left out; saved_schedule_is_clean: 'Evening
     play session' is 20 min, but the guide suggests at most 15
  9. SCORE: confidence 0.45 (low) from {'request_understanding': 0.85,
     'retrieval_strength': 0.62, 'care_coverage': 0.86, 'checks_passed': 0.89}; capped
     because a check failed
  10. WRITE: summary written in the standard style
```

## Trace 3: two retrieved notes change the plan before anything is scheduled

"Arthritis" and "hot" each retrieve a note. The plan step applies both to the senior dog
routine: three adjustments in all. The draft then has a walk at 13:00 and one at 17:00,
both inside the blocked hours, so the first check fails and one revision moves them.
From [03_heat_and_arthritis.txt](assets/sample_runs/03_heat_and_arthritis.txt).

```text
$ python -m src.main --date 2026-11-30 --ask "My 10 year old golden retriever Rex has arthritis and it's very hot today. I have 2 hours." --trace
Request: My 10 year old golden retriever Rex has arthritis and it's very hot today. I have 2 hours.
Status: planned   |   Confidence: 0.88 (high)   |   Style: standard

  ... (plan left out here; it is in the file linked above)

Trace:
  1. GUARDRAIL: request accepted
  2. PARSE: pet=Rex, species=dog, life_stage=senior, age_months=120, care_minutes=120,
     day=2026-11-30
  3. RETRIEVE: situation:hot-weather (0.23), routine:dog-senior (0.23), health:arthritis
     (0.20), routine:dog-adult (0.13), routine:cat-senior (0.12)
  4. PLAN: 8 care needs (12 tasks) from routine:dog-senior, health:arthritis,
     situation:hot-weather; care time 120 min; 3 adjustment(s) from the guides
  5. ACT: drafted 12 task(s) at the times the guides prefer
       tools: list_saved_tasks x1, add_task x12, build_daily_plan x1
  6. CHECK: 7/9 checks passed (failed: no_time_conflicts, outside_blocked_hours)
  7. REVISE: moved 'Sniff and puzzle game' from 15:00 to 15:05 because it overlapped
     'Cool water top-up'; moved 'Midday gentle walk' from 13:00 to 09:45 because it was
     inside blocked hours 10:00-18:00 (no outdoor activity in the heat of the day);
     moved 'Evening gentle walk' from 17:00 to 18:10 because it was inside blocked hours
     10:00-18:00 (no outdoor activity in the heat of the day)
       tool: detect_conflicts(day=2026-11-30) -> 1 conflict(s)
       tool: find_free_slot(minutes=10, earliest=15:00, latest=22:00) -> 15:05
       tool: find_latest_free_slot(minutes=10, earliest=06:30, latest=15:00) -> 14:50
       tool: move_task('Sniff and puzzle game', from=15:00, to=15:05) -> it overlapped 'Cool water top-up'
       tool: find_free_slot(minutes=15, earliest=18:00, latest=22:00) -> 18:10
       tool: find_latest_free_slot(minutes=15, earliest=06:30, latest=10:00) -> 09:45
       tool: move_task('Midday gentle walk', from=13:00, to=09:45) -> it was inside blocked hours 10:00-18:00 (no outdoor activity in the heat of the day)
       tool: find_free_slot(minutes=15, earliest=18:00, latest=22:00) -> 18:10
       tool: find_latest_free_slot(minutes=15, earliest=06:30, latest=10:00) -> 09:30
       tool: move_task('Evening gentle walk', from=17:00, to=18:10) -> it was inside blocked hours 10:00-18:00 (no outdoor activity in the heat of the day)
       tool: build_daily_plan(care_minutes=120) -> 12 scheduled, 0 left out, 110/120 minutes used
  8. CHECK: 9/9 checks passed
  9. SCORE: confidence 0.88 (high) from {'request_understanding': 1.0,
     'retrieval_strength': 0.57, 'care_coverage': 1.0, 'checks_passed': 1.0}
  10. WRITE: summary written in the standard style
```

## Trace 4: a problem the advisor cannot fix

A 3-month-old puppy and an owner who is out all day. The advisor moves what it can and
drops the lunch and the midday potty break. Two checks still fail, no further fix
applies, and confidence is capped at 0.45. From
[04_puppy_alone_all_day.txt](assets/sample_runs/04_puppy_alone_all_day.txt).

```text
$ python -m src.main --date 2026-11-30 --ask "Plan for my 3 month old puppy, I work 9 to 5. I have 3 hours." --trace
Request: Plan for my 3 month old puppy, I work 9 to 5. I have 3 hours.
Status: partial   |   Confidence: 0.45 (low)   |   Style: standard

  ... (plan left out here; it is in the file linked above)

Trace:
  1. GUARDRAIL: request accepted
  2. PARSE: pet=unnamed, species=dog, life_stage=young, age_months=3, care_minutes=180,
     day=2026-11-30, away=09:00-17:00
  3. RETRIEVE: routine:dog-young (0.28), situation:workday (0.21), routine:dog-senior
     (0.12), routine:dog-adult (0.11), health:diabetes (0.04)
  4. PLAN: 6 care needs (15 tasks) from routine:dog-young, situation:workday; care time
     180 min; 2 adjustment(s) from the guides
  5. ACT: drafted 15 task(s) at the times the guides prefer
       tools: list_saved_tasks x1, add_task x15, build_daily_plan x1
  6. CHECK: 8/9 checks passed (failed: outside_blocked_hours)
  7. REVISE: moved 'Training session' from 09:00 to 08:55 because it was inside blocked
     hours 09:00-17:00 (nothing is scheduled while the owner is out); moved 'Potty
     break' from 10:00 to 08:50 because it was inside blocked hours 09:00-17:00 (nothing
     is scheduled while the owner is out); could not place 'Lunch' (12:30) because it
     was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out);
     could not place 'Potty break' (13:00) because it was inside blocked hours
     09:00-17:00 (nothing is scheduled while the owner is out); moved 'Play and
     socialization' from 15:00 to 17:15 because it was inside blocked hours 09:00-17:00
     (nothing is scheduled while the owner is out); moved 'Potty break' from 16:00 to
     17:30 because it was inside blocked hours 09:00-17:00 (nothing is scheduled while
     the owner is out)
       tool: find_free_slot(minutes=5, earliest=17:00, latest=22:00) -> 17:15
       tool: find_latest_free_slot(minutes=5, earliest=06:30, latest=09:00) -> 08:55
       tool: move_task('Training session', from=09:00, to=08:55) -> it was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out)
       tool: find_free_slot(minutes=5, earliest=17:00, latest=22:00) -> 17:15
       tool: find_latest_free_slot(minutes=5, earliest=06:30, latest=09:00) -> 08:50
       tool: move_task('Potty break', from=10:00, to=08:50) -> it was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out)
       tool: find_free_slot(minutes=10, earliest=17:00, latest=22:00) -> 17:15
       tool: find_latest_free_slot(minutes=10, earliest=06:30, latest=09:00) -> 08:40
       tool: drop_task('Lunch', time=12:30) -> no free time near 12:30: it was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out)
       tool: find_free_slot(minutes=5, earliest=17:00, latest=22:00) -> 17:15
       tool: find_latest_free_slot(minutes=5, earliest=06:30, latest=09:00) -> 08:45
       tool: drop_task('Potty break', time=13:00) -> no free time near 13:00: it was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out)
       tool: find_free_slot(minutes=15, earliest=17:00, latest=22:00) -> 17:15
       tool: find_latest_free_slot(minutes=15, earliest=06:30, latest=09:00) -> 08:35
       tool: move_task('Play and socialization', from=15:00, to=17:15) -> it was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out)
       tool: find_free_slot(minutes=5, earliest=17:00, latest=22:00) -> 17:30
       tool: find_latest_free_slot(minutes=5, earliest=06:30, latest=09:00) -> 08:45
       tool: move_task('Potty break', from=16:00, to=17:30) -> it was inside blocked hours 09:00-17:00 (nothing is scheduled while the owner is out)
       tool: build_daily_plan(care_minutes=180) -> 13 scheduled, 0 left out, 105/180 minutes used
  8. CHECK: 7/9 checks passed (failed: essential_care_fits, care_spacing_ok); notes:
     everything_fits_care_time: 2 task(s) left out
  9. SCORE: confidence 0.45 (low) from {'request_understanding': 1.0,
     'retrieval_strength': 0.7, 'care_coverage': 0.85, 'checks_passed': 0.78}; capped
     because a check failed
  10. WRITE: summary written in the standard style
```

## Trace 5: requests that end without a plan

A guardrail stop is a single step. A request with no supported pet is parsed and
searched, and then declined at the plan step. From
[11_refusal_traces.txt](assets/sample_runs/11_refusal_traces.txt).

```text
$ python -m src.main --date 2026-11-30 --ask "My dog ate a whole bar of chocolate, plan his day" --trace
Request: My dog ate a whole bar of chocolate, plan his day
Status: emergency

This sounds like an emergency, so I am not going to plan a schedule. Call your
veterinarian or the nearest emergency animal hospital right now. (You wrote: "ate a
whole bar of chocolate".)

Trace:
  1. GUARDRAIL: request stopped (emergency_wording)

$ python -m src.main --date 2026-11-30 --ask "Plan my hamster's day" --trace
Request: Plan my hamster's day
Status: unsupported

I do not have a care guide for a hamster yet, so I am not going to guess. I can plan for
dogs, cats and rabbits.

Trace:
  1. GUARDRAIL: request accepted
  2. PARSE: pet=unnamed, species=None, life_stage=None, age_months=None,
     care_minutes=None, day=2026-11-30
  3. RETRIEVE: routine:dog-adult (0.19), routine:dog-young (0.12), situation:workday
     (0.11), routine:cat-young (0.09), routine:cat-senior (0.09)
  4. PLAN: no guide for 'hamster', declining

$ python -m src.main --date 2026-11-30 --ask "What is the capital of France?" --trace
Request: What is the capital of France?
Status: off_topic

I can only help plan daily care for a dog, cat or rabbit, so I am not going to guess at
this one. Try something like "Plan tomorrow for my 4 month old puppy. I have 90
minutes."

Trace:
  1. GUARDRAIL: request accepted
  2. PARSE: pet=unnamed, species=None, life_stage=None, age_months=None,
     care_minutes=None, day=2026-11-30, unrecognized=['capital', 'france']
  3. RETRIEVE: no documents matched
  4. PLAN: the request is not about pet care, declining to guess
```

## Where the reasoning lives in the code

| Step | Code |
| --- | --- |
| The loop and the fixes | `CareAdvisor._answer`, `_revise`, `_relocate`, `_shorten_to_fit` in `src/advisor.py` |
| The checks and the confidence score | `run_checks`, `score_confidence` in `src/plan_checker.py` |
| The tools and the tool-call record | `SchedulerToolbox` in `src/scheduler_tools.py` |
| Turning retrieved guides into a plan | `build_care_plan_spec` in `src/care_planner.py` |
