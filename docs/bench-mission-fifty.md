# Mission planning and completeness benchmark

December 28, 2026. Keep the baseline as the release choice. The candidate
gained two strict passes on familiar missions, tied on new missions and took
852 ms longer at the median (17.9%). Exceeding 98% required 148/150 passes.
The candidate fell ten short.

| Metric | Restored baseline | Revised |
|---|---:|---:|
| Strict overall | 136/150 (90.7%) | 138/150 (92.0%) |
| Strict on original 30 | 84/90 | 86/90 |
| Strict on new 20 | 52/60 | 52/60 |
| Written passes | 139/150 | 139/150 |
| Missions passing all three times | 40/50 | 44/50 |
| Strict passes per repeat (of 50) | 43, 47, 46 | 47, 44, 47 |
| Median written result | 2.887 s | 3.518 s |
| Median first result audio | 3.449 s | 4.431 s |
| Median generation complete | 4.751 s | 5.603 s |
| P95 generation complete | 6.394 s | 7.451 s |

## Findings

Of 150 matching mission and repeat pairs, 128 passed on both builds, ten
passed only on the revision, eight only on the baseline and four on neither.
Among those 128 shared successes the median paired slowdown was 825 ms.
The two-pass gain is too small to establish a reliable improvement.

Both builds passed 139 written checks. Three baseline answers and one revised
answer then missed speech checks. All 149 tracked responses in the candidate
matched the client ID, including failure announcements. In case 6 the voice
still reported that it could not find a result after a correct written reply.
One other session (33) never called the mission tool.

The revision recorded computed results in 55 trials. All three picnic replies
gave both the $205 total and $45 balance. Two train replies correctly gave
17:50, up from one. The third rejected an invalid plan (32).

Six retries recovered zero passes. On the safety handoff (24) both checks
scored 0.68 in each repeat, below 0.70. On the venue choice (48) all six
grounding checks scored 1.0 but a local check still rejected both drafts each
time. The trace does not distinguish missing terms from contact-role checks.
Record the specific rejection reason before changing thresholds or adding
retries. Test whether a repair limited to the missing fact can avoid a second
full draft.

All three reading-group replies (38) named the alternate room and broken
heater trigger but lacked the required conditional conjunction. Conversely,
case 1 repeat 2 passed while assigning responsibility to Nora beyond her
documented coordinator role. These are spot checks, not a full factual audit.

## What changed

The starting build matches the Python source hash of the base in the
[previous comparison](bench-mission-three.md). The candidate starts from
that implementation, keeps voice response tracking, plans required facts,
checks for missing evidence and computes arithmetic before drafting. Simple
plans can run locally. More involved plans use structured model output
alongside evidence classification. The calculator checks operands against the
goal and evidence, evaluates bounded expressions and handles clock offsets.
The writer can retry once. Both builds use the same automated scoring rules.

The benchmark used frozen copies of the Python code to isolate the mission
changes from unrelated work in the checkout. The [trial data](mission-fifty-trials.json)
includes both build hashes, the input digest, per-trial results and transcripts.

## Measurement

The same 30 missions were followed in numbering by [20 new scenarios](../tests/live/fixtures/missions_complex.json)
covering scheduling, budgets, alternatives and handoffs. The new cases were
authored for this test and frozen before either run. They were held out of
development, though they are not an independently authored test set.

Both builds used real Safari or TextEdit paired with Google Chrome, native
screen capture, Apple Vision OCR and a two-hop relationship lookup with
distractors. Browser content and temporary documents contained synthetic
records. These were read-only missions. No messages were sent to contacts.
Both used OpenAI gpt-realtime-2.1-mini for voice, gpt-6-luna for decisions
and gpt-4.1-mini for writing. The candidate also used the writing model for
structured plans when needed.

The baseline ran first. The [runner](../tests/live/mission_batch.py) grouped
missions by app pair and staggered three fresh sessions for each mission by
180 ms against the same visible windows. Repeats share conditions and can
compete for resources. Differences can reflect provider timing and model
variation as well as code changes.

Timing starts with a typed request in a connected session and includes
simulated approval, evidence collection, verification and voice generation.
It excludes setup, microphone input, human approval time and audio playback.
Times cover strict successes only. P95 uses the nearest rank.

A written pass requires one valid start_mission call, three sources, completion,
a finished response and all required patterns in the written result.
Strict passes also require those patterns in the final voice transcript.
Failures remain in the denominator. Pattern checks can miss factual errors
or penalize equivalent wording. No scores were adjusted after review.
