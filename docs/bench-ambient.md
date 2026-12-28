# Ambient project watches on macOS

Tested December 27, 2026 with real Safari, Google Chrome and TextEdit windows. The decision
provider was OpenAI `gpt-6-luna` and the voice provider was OpenAI `gpt-realtime-2.1-mini`.
[Trial data](ambient-trials.csv) includes the observed client alert and provider transcript.

## Results

Both passes scored 60/60. There were 42 correct alerts and 78 correct quiet cases.
Local filtering skipped inference on all 78 quiet cases. All 42 decision calls used the
configured model. This measures the combined system. It does not test the model's ability
to reject irrelevant candidates independently of the local rules.

| App | Passed | Median visible | Median first audio | Median response done |
|---|---:|---:|---:|---:|
| Safari | 40/40 | 290 ms | 874 ms | 1,027 ms |
| Chrome | 40/40 | 330 ms | 763 ms | 892 ms |
| TextEdit | 40/40 | 456 ms | 900 ms | 1,145 ms |
| All | 120/120 | 394 ms | 841 ms | 1,016 ms |

Across 42 alerts, nearest-rank p95 was 628 ms to the transcript, 1,097 ms to first
audio and 1,307 ms to response completion. The decision request itself took a median
178 ms and p95 294 ms. The longest wait for first audio was 1,453 ms.
There was no previous version of this watch for a speedup comparison.

## What the test measured

Each pass started with a new temporary memory directory. Each app had a new Jarvis session
and a new realtime connection. Safari and Chrome displayed locally served HTML pages updated
over an event stream. TextEdit opened temporary documents with equivalent filenames. The
runner checked the actual macOS main window title on each trial. No screenshots, customer
documents, production deployments or live CI events were used.

Each app received the same 20 English title changes per pass. Seven warranted an alert.
The other 13 included progress, a similar project name, repeated failure, negation and
events outside the requested preference. The benchmark checks a controlled vocabulary
with repeated examples. It cannot establish general accuracy on unseen workflows. A
misleading title can cause a false report. Brief changes between samples can be missed.

A positive case requires one client alert, first audio delivered to the test client,
the real decision backend, and matching project, activity and status in both the client
alert and voice transcript. “Recovered” counts as a successful finish. A quiet case
requires no alert or voice audio during its interval. Quiet cases were held for at
least 850 ms. We waited for inference on model calls and voice completion on alerts.
Latency starts when the runner issues the browser update or begins replacing the
TextEdit document. Visible time ends at receipt of the transcript message. First audio
ends at the first binary voice frame. Done ends at the provider's response completion.
These timings exclude rendering, speaker playback, microphone input and initial setup.
The test client validates protocol messages and acknowledges audio without playing it.

## Setup and memory

The first watch in each app used typed natural language through the realtime model.
The two preference-specific watches used the registered handlers directly. The runner
answered the session confirmation cards programmatically for the synthetic fixtures.
No watch persists across sessions. The benchmark reread the last 12 activity records
from disk after each app and checked that the random title marker was absent.
The recall probe asked the next session for the previous Atlas upload status.

Use pass two for setup and recall timing. In pass one the harness sometimes assigned
a tool's follow-up to the next setup turn. The second pass waited for the spoken answer
after the tool result. All three natural-language start requests reached the approval
card (621–1,216 ms) and started successfully. The voice model sometimes spoke a short
preamble before approval. Chrome and TextEdit both retrieved the correct prior status
(“finished”) with responses complete in 1,440 and 1,609 ms respectively. These two
checks are separate from the 120 title trials. The runner verified disk reload six times.

During development a setup preamble claimed a watch was active before approval. The
prompt now tells the voice model to wait for success. Only the approved handler starts
observation. Early pilot runs exposed a browser cleanup hang and a timing issue where
a preamble could be mistaken for a complete answer. Those incomplete pilots are excluded.

## Reproduce

On an unlocked Mac with Accessibility granted, start Safari, Chrome and TextEdit with
zero windows. Use a configured OpenAI voice and decision role in `~/.jarvis/settings.json`
and an API key in the environment. This incurs provider charges. Leave the windows
alone while the runner is active. Run twice for two passes.

```bash
PYTHONPATH=brain:. caffeinate -di .venv/bin/python -m tests.live.ambient /tmp/ambient-run.json
```

The JSON also includes the setup and recall probes. Run the offline unit tests with
`PYTHONPATH=brain:. .venv/bin/python -m unittest tests.unit.test_ambient`.
