# Restored baseline and window capture comparison

December 27–28, 2026. [All 180 trials](mission-capture-trials.json) were checked
against the original fixture digest and rescored from the recorded answers.

Neither build reached the 89/90 passes required to exceed 98%. No scored
mission failed from screen capture on either build. This run cannot establish
a capture reliability gain. The one-trial gap and 77 ms median difference
are too small to attribute to the change from this comparison alone.

| Metric | Restored baseline | Capture update |
|---|---:|---:|
| Strict | 86/90 (95.6%) | 85/90 (94.4%) |
| Written | 87/90 | 88/90 |
| First 18 missions, strict | 52/54 | 53/54 |
| Additional 12 missions, strict | 34/36 | 32/36 |
| Strict by repeat | 29, 29, 28 | 28, 30, 27 |
| Median written result | 2.817 s | 2.840 s |
| Median first audio after written result | 3.452 s | 3.469 s |
| Median generation complete | 4.725 s | 4.801 s |
| P95 generation complete | 6.102 s | 5.877 s |

## Reading the failures

The baseline recorded only a start acknowledgment for mission 7, counted
shipping twice on mission 18, omitted Maya on mission 25 and omitted the
58-seat capacity on mission 29.

On the capture update, the verifier withheld the travel plans in missions 14
and 19 with scores of 0.51 and 0.53 against a 0.70 threshold. Mission 25 spoke
all three prices in words while the patterns required digits. Missions 26 and
29 recorded only acknowledgments. The client marked generation complete just
138 ms and 47 ms after the written results, respectively. It cannot establish
whether a later reply would have spoken the answer. A future measurement should
track the specific response ID for the verified result and test numerical
equivalence separately.

Both builds also earned a pass on a handoff that committed coordinator Nora
to making a call without evidence (baseline 1/2, update 1/1). Automated
strict accuracy therefore does not establish full factual correctness.

## What changed

The recovered snapshot's Python source digest matches the original baseline in
[the previous records](mission-ab.json). Both benchmark packages used the same
baseline planner, writer, verifier, voice path and protocol. Only
[visual_context.py](../brain/jarvis/tools/visual_context.py) differed. The new reader
can use an unambiguous window title within the same process during an animation.
It pins the title and window ID, limits simultaneous capture requests to two and
discards a failed filter before a bounded retry. Capture stays scoped to one
approved window. Frames are never shared across sessions.

The working tree preserves unrelated features added since that snapshot. Their
interactions with the changes were outside this comparison.

## Measurement

Each build ran the same 30 synthetic missions three times in real Safari,
Google Chrome and TextEdit windows on macOS. The first 18 and additional 12
are all replays. Two windows contained local browser canvases or a temporary
RTF and canvas. The third source was a seeded relationship graph. Each case
used three fresh sessions with separate memory stores staggered 180 ms apart.
They shared the visible windows. The builds ran sequentially, baseline first.

The [runner](../tests/live/mission_batch.py) waited for both test windows to
remain visible before each case. Chrome switched away between the first two
baseline missions. We resumed at mission 2 after making this wait tolerate
temporary focus changes. All recorded trials were retained. This setup time
is excluded from latency. All errors after submitting a request count as misses.

The [original scorer](../tests/live/missions.py) checks the single tool call,
three sources, completion, valid protocol and required patterns in the written
answer. Strict scoring also requires those patterns in the last spoken transcript.
The client can mistake an acknowledgment that finishes after the written answer
for the final response. No scores were adjusted for this or for manual findings.

The clock starts with a typed request on a connected session. A test client
automatically approves matching fixtures and receives generated audio. Medians
and nearest-rank p95 use strict passes. Completion ends with voice generation.
Startup, microphone recognition, human approval time and speaker playback are
excluded. No drafts were sent. Models were gpt-realtime-2.1-mini, gpt-6-luna
and gpt-4.1-mini. The 90 trials per build share only 30 distinct prompts and
are sensitive to provider timing and desktop conditions.

For a fresh paid run, start the three apps with no open windows. Keep the desktop
unlocked and use a new output path. The runner may bring fixture apps forward.

```sh
PYTHONPATH=brain:. caffeinate -di .venv/bin/python -m tests.live.mission_batch /tmp/mission-run.json --present
```
