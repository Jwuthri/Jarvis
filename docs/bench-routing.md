# Deterministic workspace routing and background execution

The [matched trials](routing-voice.csv) compare the prior 100 recordings with the replay.
The [routing traces](routing-traces.csv) also include the 25 separate follow-up trials. All
audio hashes matched. The same strict scorer was used throughout.

| Measure | Prior run | Routing replay |
|---|---:|---:|
| Passed | 84/100 | 87/100 |
| Median answer | 1,736 ms | 1,707 ms |
| 95th percentile answer | 3,310 ms | 2,385 ms |
| STOP to cancellation | 830 ms | 1,014 ms |
| Background cases 81–90 | 4/10 | 8/10 |
| Median last notification for 81–88 | 1,268 ms (7 with notices) | 1,337 ms (8 with notices) |

The prior notification median includes a duplicate and excludes a missing delivery.
It is not a like-for-like speed comparison. The new run delivered all ten expected
notifications across eight lookup requests, including both pairs in parallel.
Case 89 checked status and 90 declined approval. Case 81 proposed a redundant status check
that the router suppressed. Case 83 made extra attempts before the calendar lookup.
Both delivered the correct result and failed the strict tool checks.

## What changed

The model proposes a tool. For recognized English requests, Jarvis uses the final transcript
to select a configured workspace operation or build a bounded plan. The dispatcher checks
the user turn again before starting and suppresses competing proposals. Background jobs
are restricted to enabled reads. They check capacity, approval, duplicate requests and
session state. A notification failure does not replay a service call. Pending checkpoints
remain available after failed delivery. A fresh chat cannot resume a saved lookup.

The grammar handles common single queries, parallel sources, note pairs, conditional copies
and selected field transfers. Unrecognized speech still relies on model planning. A model
that proposes no tool will not trigger the router. Continue checking the confirmation card.

## Failures and follow-up

| Replay misses | Observation |
|---|---|
| 1, 9 | Listed servers without discovering tools, or tried to click a text field before filling it |
| 32, 36 | Misread a note name, or spoke a guessed label despite reading the correct values |
| 38 | Malformed calendar-to-note plan |
| 42, 94 | Speech recognition confused the destination or transcribed “note” as “node” |
| 74 | Saved an incorrect deferred note name |
| 81, 83 | Extra tool proposals for background reads |
| 92 | Read both values but reported one as missing |
| 96 | Correctly skipped the absent note, but the case-sensitive trace check missed the capitalized name |
| 99 | Two proposed single calls were consolidated into one correct workflow. The scorer expects a workflow proposal |

After starting the replay, I tightened the grammar, returned resolved note labels,
added named-server discovery and improved job failure handling. I tested every original
miss once more alongside twelve other checks. Ten of the thirteen misses passed.
Cases 42 and 94 stopped without writing. Case 81 again produced an extra status request.
Other previously passing scenarios also varied. The targeted results do not change the
87/100 replay score. The final revisions have not had another full 100-command run.

## Method

The [original protocol](bench-century.md) describes the fixtures. The replay used live
Jarvis with OpenAI gpt-realtime-2.1-mini, synthesized macOS speech fed as microphone
frames, simulated playback and automated test clicks. Public GitHub and OpenAI docs
were live. Private Google, Slack and Notion data were staged. The replay used one
process with up to four concurrent workspace sessions plus the original serial tests.
The previous run used two overlapping processes. Load and model variation can affect
timings. Answer times cover 99 commands including failed answers. Notification times
end at the final transcript event, not audible playback. The STOP command is separate.

To rerun with a new tag, use the paid live harness on macOS.

```bash
PYTHONPATH=brain:. .venv/bin/python -m tests.live.workspace_voice myrun {1..100}
PYTHONPATH=brain:. .venv/bin/python -m scripts.report_workspace_voice --extended myrun > /tmp/myrun.csv
```
