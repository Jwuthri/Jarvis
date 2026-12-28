# Jarvis voice benchmark with memory and background jobs

Two full runs used matching hashes for all 100 recorded commands. The [trial CSV](century-voice.csv)
contains commands, verdicts, timings and audio hashes. Targeted replays were excluded.

| Measure | First build | Revised build |
|---|---:|---:|
| Passed | 73/100 | 84/100 |
| Median answer | 1,617 ms | 1,736 ms |
| p95 answer | 2,791 ms | 3,310 ms |
| Spoken STOP to cancellation | 852 ms | 830 ms |
| Original integration checks, 1–11 | 11/11 | 10/11 |
| Service and note commands, 12–33 | 9/22 | 21/22 |
| Workflows, clarification and safety, 34–50 | 9/17 | 13/17 |
| Fact saving and retrieval, 51–70 | 20/20 | 20/20 |
| Deferral and restart, 71–80 | 7/10 | 10/10 |
| Background work, 81–90 | 10/10 | 4/10 |
| Additional workflows and corrections, 91–100 | 7/10 | 6/10 |

## Interpretation

Both builds used Jarvis Session with the live OpenAI gpt-realtime-2.1-mini backend and
recorded macOS Samantha commands streamed through the microphone protocol. The harness
emulated playback and approval clicks. Latency includes 99 spoken answers per batch,
including failures. It measures end of command to first answer audio after the last tool
or first audio for a direct answer. The p95 is nearest rank. A background answer can be
an acknowledgement. The separate notification column records the last delivered transcript
notice relative to the same start. STOP uses the second command and cancelled tool result.

The first build offered a separate background tool that the model frequently chose for
ordinary requests. The harness rejected those unexpected proposals, yielding quick failures.
Transcript-based routing recovered most of those reads. Background cases regressed on extra
notification calls, discovery, duplicated requests and note names. Three failed cases (81–83)
actually delivered the right result but also invoked extra tools. The revised misses were
3, 29, 36, 40, 41, 42, 81, 82, 83, 86, 87, 88, 91, 93, 96 and 99. In case 3 a wrong key
returned an empty string by coincidence. In 93 the copy succeeded outside the requested plan.

After the full replay, a 17-case check exposed a wrong sandbox overwrite after “note” was
transcribed as “node,” a false copy confirmation after a missing field, and unwanted saved
checkpoints. The last six-case check verified a safe refusal for the ambiguous destination,
a successful copy with independent readback, correct paired note retrieval and a deferred read.
Cases 74, 91 and 93 passed. Case 42 safely stopped, 88 delivered both results after an invalid
plan and 96 used a standalone read. Those three still failed strict scoring. The last checks
cannot establish a new full-suite score.

## Boundaries and reproduction

Real GitHub, OpenAI docs, Mac state, isolated Chromium pages, temporary notes and the local MCP
transport were exercised. Google, Slack and Notion used staged API responses. No personal account
changes or external sends were tested. Memory reads and resumptions use a new store loaded from
disk with seeded data. Each command has an isolated session except the shared scratch store for
the original integration tests. Parallel lookup overlap is checked through timestamps. Concurrency
during a separate conversation and long outages need more live testing. The speech scorer uses
patterns and trace checks, not a general judge of conversational quality.

Cases 1–50 and 51–100 ran in separate processes with up to four concurrent workspace trials each.
The first 11 integration trials run serially alongside them. The batches overlapped and the two
halves of the revised run started at different points during tuning. Machine load varies.
Per-command cost estimates overlap and must not be summed. Results are development measurements.

Run from the repository root on macOS with live voice credentials, Chromium and MCP installed.
The commands use paid voice calls and briefly focus Calculator. Choose new tags for every run.

```bash
PYTHONPATH=brain:. .venv/bin/python -m tests.live.workspace_voice newtrial {1..100}
PYTHONPATH=brain:. .venv/bin/python -m scripts.report_workspace_voice --extended newtrial > /tmp/newtrial.csv
```
