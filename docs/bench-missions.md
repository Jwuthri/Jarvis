# Project missions on macOS

December 27, 2026. Jarvis used real Safari, Chrome and TextEdit windows, Apple Vision
OCR, OpenAI gpt-realtime-2.1-mini, gpt-6-luna and gpt-4.1-mini.
[Trial data](mission-trials.json) includes requests, individual decision calls,
written answers, voice transcripts and timings.

## Results

| Suite | Automated pass | First audio | Visible result | First result audio | Response complete |
|---|---:|---:|---:|---:|---:|
| First attempt | 11/12 | 1.23 s | 2.95 s | 3.52 s | 4.87 s |
| Replay after changes | 12/12 | 0.53 s | 2.98 s | 3.46 s | 4.73 s |
| Six new missions, first attempt | 4/6 | 1.46 s | 2.97 s | 3.75 s | 5.00 s |
| Same six after capture and goal fixes | 4/6 | 0.50 s | 3.66 s | 4.19 s | 5.40 s |
| After separating setup from task | 6/6 | 1.17 s | 3.43 s | 4.03 s | 4.74 s |
| After voice instruction change | 4/6 | 0.40 s | 2.95 s | 3.44 s | 4.90 s |

Times are medians over automated passes. First audio can be a preamble.
Response completion means the end of generation. It excludes playback time.
The first and replay suites used the [same twelve requests](../tests/live/fixtures/missions.json).
The [six additional missions](../tests/live/fixtures/missions_holdout.json) were kept
out of development runs before their first trial. Small synthetic suites cannot
establish a general success rate or isolate the speedup from parallel execution.

**Manual review lowered the scores.** The automated check looks for the presence of
required facts. It does not reliably detect extra claims. On the first attempt,
case 5 failed window identity verification. Case 6 treated the browsers as the
organizations experiencing problems. Case 8 added AM to a time with no daypart.
That leaves nine of twelve on a stricter reading. The replay fixed those issues,
but case 1 committed Nora to making a call, and case 4 assigned collection to Marta.
The graph only identified the coordinators. I count ten of twelve on the replay.
The writer now explicitly separates proposed actions from commitments.

On the six fresh missions, the initial run missed a marked line in TextEdit and
the voice model dropped a request for the price difference. The result included
both prices but omitted the savings. The next run recovered those two cases after
adding a second OCR resolution and preserving the user's own project-scoped
instruction. Verification then withheld the picnic and travel answers. The next
run separated a standalone setup sentence from the task and kept the 0.70
threshold. The data keys in table order are `first`, `replay`, `holdout`, `final`,
`reviewed` and `voice`. Do not pool replays as additional unseen requests.

On first exposure across both suites, 15 of 18 met the automated criteria.
Removing the two unsupported claims above leaves 13 of 18. These cases span
different revisions and are development evidence, not an estimate of the final
build's accuracy on new missions. The application contents and graph are staged,
with clear project labels. Real-world source selection is likely harder.


## Voice review

Audio can arrive without the requested facts. In case 3 of the third six-case run
the screen showed the correct draft, but voice only reported that work was in
progress. We changed the voice instruction to read the final answer, and added a
separate `strict` field requiring the expected terms in the last spoken transcript.
We calculated this field retrospectively for older runs. The first twelve scored
9/12 on that test, their replay 10/12. One replay miss spoke 5:30 PM instead of
17:30, which is equivalent. The six new cases scored 4/6, 4/6, then 5/6 on that
test. These checks are literal and do not detect invented additional claims.
Across first encounters, 13/18 passed the written and spoken term checks, and
11/18 remained after also excluding the two unsupported details from review.
This is a small development sample spanning revisions.

On the final six-case replay, four missions passed both checks. Two stopped because
Jarvis could not verify an approved window. No source requirement was relaxed.
All four completed replies included the required spoken details. The earlier
missed draft was one of the two window failures, so that specific voice fix
remains unverified. Timing on four successes cannot establish a speedup.

## Method

Each case creates a new session and temporary on-disk graph with four links.
Two links connect Orion to a team and that team to its coordinator. Another
project shares the team name with a different owner. A disconnected link
tests whether unrelated facts leak into the answer. Setup seeds the graph via
the production storage method. The measured prompt does not name the coordinator.

The user request goes as typed text through the realtime model. A test client
answers an approval card only for a mission with the expected project and app
pair. The first half of each suite uses two local browser canvases. The second
half uses a temporary rich-text document and a Chrome canvas. All content is
synthetic. The windows show project-marked lines. The test does not access live
inboxes, book appointments, send messages or exercise the microphone.

The planner chooses a deliverable. Three concurrent workers collect and classify
two app sources and a two-hop graph neighborhood. They have fixed roles and
no write tools. The process serializes the first cold framework load. Network
calls start as each source becomes available. The planner and graph decision
overlapped in all twelve replay cases, and the app decisions overlapped in
eleven. The graph request generally finished before OCR. The system reruns
the reads while the decision model checks the written answer. The threshold
is 0.70. Model agreement does not prove factual correctness.

Timing starts just before submitting the typed request to an already connected
session, after opening the windows. The score requires one start_mission call,
three sources, completed verification, matching answer terms, valid protocol
messages and a voice response. It checks the written result for required terms.
The recorded transcripts allow separate review. Latency depends on provider
load, model preambles and the timing of the simulated approval.

## Reproduce

Start Safari, Chrome and TextEdit with no windows. Grant Accessibility and
Screen Recording on an unlocked Mac. Configure OpenAI decision and voice
roles and an API key. The live tests incur provider charges.

```bash
export PYTHONPATH=brain:.
.venv/bin/python -m unittest tests.unit.test_missions
caffeinate -di .venv/bin/python -m tests.live.missions /tmp/missions.json
caffeinate -di .venv/bin/python -m tests.live.missions /tmp/holdout.json --holdout
```
