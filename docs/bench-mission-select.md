# Selective planning, targeted edits and semantic verification

December 28, 2026. The candidate gained five strict passes and reduced
median completion by 106 ms (1.8%). Exceeding 98% required 148/150.
The small improvement in median latency needs confirmation. Keep the
candidate for development and address the remaining factual errors before
relying on the automated score.

| Metric | Revised baseline | Candidate |
|---|---:|---:|
| Strict overall | 138/150 (92.0%) | 143/150 (95.3%) |
| Strict on original 30 | 85/90 | 87/90 |
| Strict on other 20 | 53/60 | 56/60 |
| Written passes | 138/150 | 144/150 |
| Missions passing all three times | 42/50 | 44/50 |
| Strict passes per repeat (of 50) | 45, 46, 47 | 48, 49, 46 |
| Median written result | 3.787 s | 3.446 s |
| Median first result audio | 4.631 s | 4.331 s |
| Median generation complete | 6.003 s | 5.897 s |
| P95 generation complete | 8.362 s | 7.364 s |

## What changed in the answers

The builds shared 132 strict passes. Eleven mission and repeat pairs passed
only on the candidate, six only on the baseline and one failed on both.
For the 132 shared passes the median paired improvement was 316.5 ms to
the written answer and 81 ms to completed voice generation.

The candidate recorded 80 local factual plans, 18 local time calculations
and 48 model plans. Four trials stopped before recording a plan. All three
targeted edits occurred on the same venue comparison (48). They restored
the missing 40-seat requirement and kept the correct recommendation of
West, with 42 seats and a ramp. All three baseline attempts failed. This
is evidence for one type of repair. There were no other live edits to assess.
All three candidate train replies (32) gave 17:50, up from two.

## Seven strict misses

| Cases | Count | What happened |
|---|---:|---|
| 50 | 2 | Invalid calculation plans stopped the repair-budget brief before drafting. The successful attempt gave $423 total and $177 remaining. |
| 38, 47 | 2 | Extra ambient_start or mission_status calls violated the one-tool rule even though both answers matched the expected content. |
| 7 | 1 | The voice model said it could not find the completed handover. Its response ID matched. |
| 24 | 1 | Window title check failed. |
| 30 | 1 | The mission decision model was unavailable. |

All 150 tracked candidate voice IDs matched, including failure announcements.
A matched ID does not guarantee faithful speech.

## Factual accuracy caveat

The two passing candidate safety handoffs (24, repeats 2 and 3) asserted
a deadline before the event began. The sources only identified two pending
checks. Counting those unsupported deadlines as failures would leave at
most 141/150 (94%) on the same strict criteria. In the pickup plans (4)
the wording also implies a specific team will collect the coats, which the
sources do not explicitly establish. These spot checks are not a complete
audit of either build. The table retains the original scoring rules.

## Changes under test

The [last revised build](bench-mission-fifty.md) is the new baseline. Its
Python source digest matches the previous report's updated entry. Each
build ran from a frozen snapshot. Only `mission_plan.py` and `missions.py`
differ between the snapshots. The candidate records the planning route and
rejection categories, which the test client copies after timing.

* Simple factual briefs and unambiguous clock offsets or gaps use a local
  plan. Ambiguous and arithmetic-heavy requests can use structured AI
  planning. All routes still use real models to classify evidence, draft,
  verify and speak.
* On rejection, the writer gets the existing draft and the reason. It can
  replace one uniquely matched span or append a missing fact. An ambiguous
  or unchanged edit fails. Before delivery Jarvis checks the result again,
  including fresh reads of the windows and graph.
* The semantic check asks about omissions, unsupported assertions, conditions,
  uncertainty and who is responsible. Ordinary source words can be rephrased.
  Required quantities, computed values and named price options retain local
  checks. The verification threshold remains 0.70.

## Test design and limits

All 50 prompts, expected patterns and app pairs are unchanged. Missions
31–50 were new in the previous experiment and are now repeat cases.
The [runner](../tests/live/mission_batch.py) uses Safari or TextEdit paired
with Google Chrome. It reads synthetic records in real windows through
macOS capture and OCR plus a relationship graph with distractors.
These read-only missions use simulated approval and send no messages.

OpenAI gpt-realtime-2.1-mini handles voice, gpt-6-luna handles decisions
and gpt-4.1-mini handles writing, model-based plans and candidate edits.
The [trial records](mission-select-trials.json) contain the input and build
hashes, per-trial response text, transcripts, decision calls and timings.

The baseline ran first. Low-priority local unit tests overlapped parts of
both runs. Three sessions per mission started 180 ms apart against shared
windows. Provider load, local contention and correlated repeats limit
conclusions about small differences or any individual change.

The timer starts at the typed request in a connected session. It includes
simulated approval, source reads, model calls and response generation. It
excludes setup, microphone input, human delay and audible playback.
Result audio means the start of the final answer. Latencies cover strict
passes only and p95 uses the nearest rank.

The [unchanged scoring rules](../tests/live/missions.py) require a valid
protocol, one start_mission call, three sources, completion, finished voice
generation and all expected patterns in the written answer. Strict scoring
also requires those patterns in the spoken transcript. All trial failures
stay in the denominator. The production semantic verifier does not grade
the benchmark. Matching words can miss factual problems, and a valid
paraphrase can fail a pattern.
