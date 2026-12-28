# Background mission comparison on macOS

December 27, 2026. [Trial records](mission-ab.json) include the delegated requests,
decision calls, written results, final voice transcripts and individual timings.

## Results

| Build | Written | Strict original 18 | Strict new 12 | Strict overall | Median written | Median generation complete |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 85/90 | 49/54 | 35/36 | 84/90 (93.3%) | 2.77 s | 4.51 s |
| First update | 80/90 | 44/54 | 35/36 | 79/90 (87.8%) | 2.82 s | 4.93 s |
| Second update | 71/90 | 36/54 | 35/36 | 71/90 (78.9%) | 2.68 s | 4.65 s |
| Latest, interrupted | 14/51 | 8/33 | 6/18 | 14/51 (27.5%) | 2.91 s | 4.96 s |

No build cleared 98%. The latest run recorded three trials each for 17 missions.
It stopped during the next mission. The 39 outstanding trials have no scored
record. The latest subset is not directly comparable with the full runs.
Of 51 records, 20 reached the factual verifier after writing, 14 completed and
all 14 passed the pattern checks. The other 37 failed before delivery. Logs
showed off-screen windows, capture timeouts and runtime or lookup errors.
The second update included a pause during case 14 to restore the desktop.
No reliable speedup or isolated model accuracy change can be inferred.

Manual checks found additional issues. The baseline assigned Nora a call without
evidence. The first update named the project as a coordinator in one answer.
It also lost one strict pass when correct prices were spoken as number words.
The second update sometimes repeated a masked name before the actual contact.
The latest code strips echoed footers and rejects remaining masked names.

## Method

We froze the [original twelve](../tests/live/fixtures/missions.json),
[previous six](../tests/live/fixtures/missions_holdout.json) and
[twelve new missions](../tests/live/fixtures/missions_new.json) before running the baseline.
The new cases include pickup timing, price comparisons, seating constraints,
invoice reconciliation and conflicting schedules. The first update was frozen
before reviewing the new results. We revised the build after finding issues
during that run. Subsequent builds therefore replay all 30 cases.

Each build ran three separate Jarvis sessions per mission, staggered by 180 ms
against the same two windows. Sessions used fresh temporary memory stores with
a two-hop team and coordinator link and unrelated distractors. A window outage
can affect all three sessions. These trials share the same 30 prompts and are
correlated. The initial baseline and two development builds ran sequentially. Network
conditions and desktop changes affected those comparisons.

The raw keys in chronological order are `baseline`, `candidate`, `final`
(second development build) and `controlled` (latest workspace changes).
Each scored case used three sessions. The last runner additionally checked
window visibility before launching each case and could bring fixture apps forward.
This setup step was outside the timer. The two main windows still had to be
available during capture and verification. Frozen Python packages excluded unrelated
workspace edits made after the initial snapshot.

A separate six-session stress test ran both builds concurrently on cases 1–6,
13 and 14. We stopped it when macOS screen capture repeatedly failed. The
runner closed the fixtures during case 14. Its 24 attempts per build are
preserved separately in `pairedBase` and `paired` and excluded from the
single-build comparison. Neither build delivered a strict pass in that stress
test. A separate single-window probe also encountered capture service errors.

Safari and Chrome displayed local canvas text for 15 missions. TextEdit and
Chrome displayed temporary RTF and canvas text for the other 15. All inputs
were synthetic. The real application windows were captured through macOS and
read with Apple Vision. The client used a typed request after connecting to
OpenAI Realtime, automatically approved the matching test card and received audio.
The test excludes microphone recognition, human approval time, speaker playback
and startup. Missions are read-only. The runner does not send drafts.

The models were gpt-realtime-2.1-mini for speech, gpt-6-luna for planning,
source classification and verification, and gpt-4.1-mini for composition.
All builds use the [same scoring code](../tests/live/missions.py). A written pass
requires exactly one start_mission call, a completed state with three sources,
valid protocol, completed audio response and required patterns in the written
result. A strict pass also requires those patterns in the last spoken transcript.
The patterns can miss equivalent wording and accept incorrect extra claims.
The first audio after a written result may still belong to an acknowledgment.
Timings use strict passes and measure from the submitted request through client
receipt or the voice response completion event. P95 uses nearest rank.

## Repeating the test

On a Mac with the configured models, required permissions and no windows open in
the three apps, run the following from the repository root. It makes paid calls.
Use a fresh report path per build. Reuse a path only to resume an interrupted
run of the same code and settings.

```sh
PYTHONPATH=brain:. caffeinate -di .venv/bin/python -m tests.live.mission_batch /tmp/mission-results.json
```

Add `--present` to use the visibility check enabled on the last build.
It may bring the temporary test windows forward. Keep the three apps on the
active desktop and let the suite finish before switching Spaces.
