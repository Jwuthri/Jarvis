# Mission voice, verification and arithmetic benchmark

December 28, 2026. The revised build tied the starting build on strict accuracy.
It took 275 ms longer to finish generating the median successful reply. There
was no measured overall gain. Exceeding 98% requires 89 of 90 strict passes.

| Metric | Starting build | First implementation | Revision |
|---|---:|---:|---:|
| Strict | 83/90 (92.2%) | 81/90 (90.0%) | 83/90 (92.2%) |
| Written | 84/90 | 81/90 | 83/90 |
| Original 18 | 51/54 | 48/54 | 50/54 |
| Additional 12 | 32/36 | 33/36 | 33/36 |
| Passes in repeats 1, 2, 3 | 27, 30, 26 | 26, 28, 27 | 27, 28, 28 |
| Median written | 2.965 s | 2.945 s | 2.975 s |
| Median result audio start | 3.612 s | 3.825 s | 3.850 s |
| Median generation complete | 4.918 s | 5.110 s | 5.193 s |
| P95 generation complete | 6.151 s | 6.214 s | 6.879 s |

## Findings

Every revised voice completion matched the client response ID, including
failure announcements. All 83 written passes also passed speech checks.
Thirty trials recorded a total of 42 rendered calculation slots. All three
printing comparisons correctly counted shipping once. The starting build
counted it twice in one repeat. A voice handshake timeout in the first
implementation remained in the denominator.

The revision missed the requested spending total in three picnic replies.
It correctly gave the balance. One decision fell back to a heuristic and
the mission refused to proceed. Three tour calculations exhausted the draft
budget before verification. A separate writer probe reproduced a reference
to a computed clock that the calculator would not accept as input.

Three of six second attempts passed the automated checks. Those three answers
claimed 30 minutes of overlap when only the second event's start time was
known. Counting those unsupported claims as failures gives at most 80/90
(88.9%) in a factual review. Other outputs repeated numbers or price totals.
The automated metric is not a full factual audit.

The working tree includes follow-up changes to suppress adjacent repeated
calculation results and accept a clock computed earlier in the same draft.
They passed targeted tests after the revision was frozen and have no live
benchmark score. No earlier outputs were rewritten or rescored.

## How it works

- The OpenAI voice queue isolates mission notices from other notifications.
  A unique metadata token on the response request links the returned completion
  to the mission. Its voice state records generation, interruption or failure
  separately from the written answer. Generation does not prove playback.
- A rejected draft gets one rewrite from the original facts. Invalid arithmetic
  and unsupported personal commitments use the same retry budget. The acceptance
  threshold stays at 0.70. Each verification reads the two windows and checks
  the saved graph again. Changed evidence stops the mission.
- The model can request calculations in the draft. A local decimal evaluator
  accepts bounded arithmetic, clock offsets and same-day elapsed minutes. It
  rejects unrecognized operands and never executes Python from the draft. The
  revised version can use an earlier computed subtotal, compare named offers
  and calculate savings. The model still chooses which operations to request
  and how to interpret their results.

## Test conditions

All three builds used the same 30 previously seen requests, three trials each.
The [raw data](mission-three-trials.json) uses keys `base` for the starting
build, `stable` for the first implementation and `final` for the revision.
Frozen copies isolated the mission changes from unrelated workspace edits.
The additional revision followed observed calculator failures. The results
are development measurements on a fixed set of prompts.

Three independent sessions shared each pair of visible real macOS windows
and started 180 ms apart. Half used Safari and Chrome and half used TextEdit
and Chrome. Jarvis read synthetic project lines via Apple Vision OCR and
used an isolated relationship graph for each session. The models were
gpt-realtime-2.1-mini, gpt-6-luna and gpt-4.1-mini. No drafts were sent.

The [runner](../tests/live/mission_batch.py) uses an already connected
session, typed request and automatic test approval. The clock includes model
inference, window capture, verification, any rewrite and generation of the
spoken answer. It excludes startup, microphone recognition, human approval and
speaker playback. Times use strict passes. P95 uses nearest rank.

[Scoring](../tests/live/missions.py) requires one mission tool call, valid
protocol, three sources, completed verification and all required patterns in
the written result and final voice transcript. The timing correction was
applied to all builds. The client tracks audio and completion for the response
following dispatch of the mission notice. Earlier runs could count a start
acknowledgment as the answer. Compare results within this experiment.
Pattern checks can reject equivalent formatting or accept unsupported claims.

To repeat a paid run, use a new output path with the three apps running,
no windows open in them and the screen unlocked.

```sh
PYTHONPATH=brain:. caffeinate -di .venv/bin/python -m tests.live.mission_batch /tmp/mission-run.json --present
```
