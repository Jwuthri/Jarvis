# Mission reliability on 50 repeated scenarios

December 28, 2026. The corrected build passed 145/150 strict checks
(96.7%), three more than the fresh baseline. Exceeding 98% requires
148/150. Median completion was 78 ms slower, and p95 was 74 ms faster.
There is no clear overall speed gain.

| Metric | Revised baseline | Candidate | Corrected |
|---|---:|---:|---:|
| Strict overall | 142/150 (94.7%) | 123/150 (82.0%) | 145/150 (96.7%) |
| Strict on original 30 | 85/90 | 76/90 | 89/90 |
| Strict on other 20 | 57/60 | 47/60 | 56/60 |
| Written passes | 142/150 | 123/150 | 145/150 |
| Missions passing all three times | 46/50 | 31/50 | 47/50 |
| Strict passes per repeat (of 50) | 47, 48, 47 | 41, 42, 40 | 49, 47, 49 |
| Median written result | 3.441 s | 3.412 s | 3.412 s |
| Median first result audio | 4.278 s | 4.408 s | 4.401 s |
| Median generation complete | 5.830 s | 5.919 s | 5.908 s |
| P95 generation complete | 7.825 s | 7.951 s | 7.751 s |

## Interpretation

The corrected build and baseline shared 137 strict passes. Eight passed
only on the correction and five only on the baseline. On shared successes,
the median paired change was 1 ms slower to text and 27 ms faster to
completion. Three baseline misses clustered just before an interruption.
Excluding those same three trial pairs from both builds as a sensitivity
check leaves each at 142/147. The headline score includes every trial.

All 150 corrected trials used exactly one start_mission call. All 150
voice response IDs matched, including five failure notices. Every written
pass also passed transcript checks. All 24 model-supplied “Project Orion”
names cleared binding, with 22 strict passes. All six locally planned
budgets passed, including three replies with $423 total cost and $177
remaining on case 50. No corrected trial triggered a decision-model
retry. Its recovery behavior was tested with simulated transient failures.

Four misses were source changes on reread (case 7 repeat 2 and all of
case 40). The traces cannot distinguish OCR variability from actual changes.
One train reply (32 repeat 2) was missing a required quantity and failed
grounding after an edit. Four of five targeted edits passed strict checks.

## Where the scores diverged

The baseline had one wrong tool call (19), one project-name mismatch (7),
three title failures (12) immediately before the runner lost a temporary
window, and three invalid repair-budget plans (50). After 93 trials the
runner could not verify its temporary window for cleanup. It resumed from
the saved checkpoint with fresh windows and retained every trial.

The first candidate failed 25 times when the model supplied “Project Orion”
for the saved project “Orion”. The title guard correctly refused to read an
unmatched window. A delay cannot correct a project identifier. Two more
safety handoffs (24) failed grounding after one edit each. The corrected
build changes only project-name resolution, leaving verification intact.
The three runs are sequential, so variation unrelated to the code can
still affect scores.

## Factual spot checks

The corrected build's safety handoffs (24, repeats 1 and 3) asserted a
requirement to finish before final approval. The sources described pending
checks without a deadline. Two passing train replies (32, repeats 1 and 3)
gave the correct 17:50 departure but added a platform arrival of 18:10.
A 22-minute walk from 17:50 ends at 18:12. All four replies passed the
unchanged checks. The task patterns do not catch these added assertions.
The baseline also added an unsupported approval deadline in case 24,
repeat 3. These are examples from spot checks, not an exhaustive audit.

## Changes tested

The baseline matches the Python source hash of the updated build from the
[previous comparison](bench-mission-select.md). The candidate was frozen
before its first trial. It differs in six files across the mission tools,
window reader, session instructions and OpenAI Realtime adapter. Other work
in the checkout is excluded.

* A local calculator recognizes a single dollar budget with itemized flat
  costs. It computes the total and remaining balance using the existing
  bounded calculator. More complicated plans still use the model.
* Explicit English typed mission starts narrow the initial idle response to
  the mission tool when available. The model still generates arguments and
  the session requires approval. A standalone successful start acknowledgment
  cannot invoke more tools. Voice requests also get clearer session guidance.
* Narration references the specific assistant item carrying the result. Its
  contents stay outside privileged instructions. The writer is also instructed
  to avoid deadlines and commitments inferred from common practice.
* Initial window binding can retry an unmatched title up to four times at
  80 ms intervals. Each attempt checks process and screen permissions. A
  changed title after binding still stops the read.
* On transient failure, the decision step retries the configured model once.
  A heuristic fallback cannot authorize a mission or verify a draft.

The third build adds only a project-name check before the approval card,
graph lookup and window binding. When the model adds the word “Project”
to an explicit project name in a start command, the saved shorter name
can be used if it is unambiguous. Conflicting saved names require
clarification. The frozen candidate scores were retained.

## Test design

All three builds ran the [same 50 missions](../tests/live/mission_batch.py)
three times each. All cases were familiar. Safari or TextEdit and Chrome
showed synthetic records in real windows. The runner used macOS capture,
Vision OCR and a project relationship graph with distractors. The missions
read data, with simulated approval and no messages sent to contacts.

OpenAI gpt-realtime-2.1-mini handled voice, gpt-6-luna handled decisions,
and gpt-4.1-mini wrote the answers and generated model-based plans and edits.
A separate short voice protocol check is excluded from the 450 trials.

The [scorer](../tests/live/missions.py) requires exactly one start_mission
call, valid protocol, three sources, completion, finished voice generation,
and all required patterns in the written result. Strict passes also require
the patterns in the final voice transcript. Every failed attempt counts.
A matching transcript can still contain an unsupported assertion. Conversely,
a valid paraphrase can miss a pattern.

Time starts at the typed request in a connected session and includes
simulated approval, reads, model calls and generation. Setup, human approval
delay, microphone input and audible playback are excluded. The first result
audio is the beginning of the final answer, separate from acknowledgment.
Latencies use strict passes only, with nearest-rank p95. The baseline ran
first. Sessions for each mission started 180 ms apart and shared windows.
Concurrent local testing, shared resources and provider variability can affect
timing. The repeats are correlated.

[Trial records](mission-five-trials.json) include all three source digests, the
input hash, tool calls, decisions, response text, transcripts and timings.
