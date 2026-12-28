# Jarvis workspace voice trials

Four runs used the same 50 recorded commands. The [trial CSV](workflow-voice-trials.csv)
contains the commands, audio hashes, pass flags and timings. The same scoring code was applied
retrospectively to every run, including checks added after reviewing transcripts.

| Run | Passed | Median answer | p95 answer | STOP |
|---|---:|---:|---:|---:|
| workbase | 33/50 | 2074 ms | 5215 ms | 1042 ms |
| workcheck | 38/50 | 1812 ms | 3379 ms | 996 ms |
| verified50 | 40/50 | 1926 ms | 2923 ms | 987 ms |
| finalvoice | 40/50 | 1824 ms | 2771 ms | 1073 ms |

The last batch resumed after 32 trials. No completed trials were replaced.
All 11 original integration scenarios passed the final run. Of the 10 cross-tool cases
(34 through 43), only 35, 40 and 41 passed the strict checks. The 95% goal remains open.
Responses vary across runs. These are development trials on a fixed suite with one synthetic voice.

## What ran

The live Jarvis Session connected to OpenAI gpt-realtime-2.1-mini, with Marin output
and 260 ms end-of-speech detection. macOS Samantha speech entered the microphone frame
path in real time. The harness simulated playback and clicked test confirmations. Human
reaction time, room noise and speaker latency are excluded. Median and nearest-rank p95
cover 49 responses including failures, measured from end of command to first audio after
the last tool result, or first audio for replies without tools. STOP measures the interval
from the end of the second spoken command to the cancelled tool result.

Cases 1–11 exercise a scratch MCP store, real Mac state and Calculator focus, and real
Chromium with controlled pages. Cases 12–19 use the real stdio MCP server with staged
Google, Slack and Notion responses. Cases 20–26 hit GitHub and the hosted OpenAI
documentation MCP service. Cases 27–33 use isolated local files. Cases 34–43 combine
sources and actions. Cases 44–50 exercise clarification, STOP, correction, missing data,
refusal and a delivered reminder. Authenticated private services still need live validation.
Nothing was sent to a recipient.

Scoring checks tool outcomes, expected operations, speech patterns and independent state
where available. It checks requested workflow grouping and counts extra successful operations
against the score. Name and message comparisons normalize punctuation and case. The original
11 use the integration trace scorer. The speech checks are heuristics and can miss errors.
The first 11 run serially. Up to four additional sessions run concurrently. Baseline and
first replay ran those groups separately, so timings include different machine loads.
Concurrent trial costs overlap and must not be summed.

## Findings

Structured MCP results fixed failed readbacks and missing reference fields. A restricted
GitHub redirect and transcript checks corrected several bad repository requests. A staged
denial exposed a false success in the baseline. The next run overwrote the wrong sandbox
note in case 42. The destination check now stops a conflicting save before approval.

| Final misses | Observed behavior |
|---|---|
| 21, 29 | Correct answer or state, with a duplicate GitHub fetch or extra note read |
| 34, 38, 39 | Correct values, but separate calls or extra reads instead of the requested plan |
| 36, 37 | Mislabelled a note value or asked for a source name already supplied |
| 42 | The spoken name was ambiguous to transcription. The write stopped safely |
| 43 | Described a draft without giving the requested reply |
| 49 | The save was blocked, but Jarvis incorrectly said the completed read had been blocked |

After the full batch, identical reads in one parallel group were consolidated while preserving
positional references. Stopped workflows now identify completed tools and the failed step.
These changes are excluded from the full-batch figures. A separate replay of the ten misses
passed 21, 34, 38, 39 and 49. Case 49 accurately reported the cancelled save. Case 21 used
a single lookup, so only the unit test directly exercised duplicate consolidation. The other
five still failed on redundant reads, note naming or unnecessary clarification. This selected
replay cannot establish a new overall accuracy rate.

## Reproduction

Run from the repository root on macOS with the MCP dependency, Chromium and the OpenAI
provider configured. Trials use paid voice requests and briefly focus Calculator.
Choose fresh tags for each run.

```bash
PYTHONPATH=brain:. .venv/bin/python -m tests.live.workspace_voice trial-a
PYTHONPATH=brain:. .venv/bin/python -m scripts.report_workspace_voice trial-a > /tmp/voice-trials.csv
```

An example dependent plan for the workspace launcher follows. The second approval shows
the actual text. The server reads the destination back after saving.

```json
[
  {"tool":"note_read","args":{"name":"city"}},
  {"tool":"note_save","args":{"name":"trip","text":"$1.text"},"when":{"ref":"$1.found","equals":true}}
]
```
