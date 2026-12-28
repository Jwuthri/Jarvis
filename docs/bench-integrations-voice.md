# Jarvis live integration voice benchmark

## Voice latency follow-up

The latest full run (`fast260`) passed 11/11 trace checks. I reviewed each spoken answer
against the tool results. All 11 reported the right outcome, including the two rejected edits.
None spoke before the last tool result. The previous `validated` run spoke introductions
on 6/11 commands. Median time from the end of speech to the answer fell from 3,199 ms
to 1,996 ms (38% less). The first audible sound moved from 1,398 ms to 1,996 ms because
the new run went straight to the answer. The slowest answer fell from 4,964 to 3,049 ms.

| Scenario | Previous answer | New answer | Trace |
|---|---:|---:|---|
| List tools | 2960 ms | 1996 ms | Pass |
| Store and verify | 2682 ms | 2766 ms | Pass |
| Read empty key | 3440 ms | 1904 ms | Pass |
| Volume | 1929 ms | 1919 ms | Pass |
| Mute state | 1818 ms | 1510 ms | Pass |
| Calculator focus | 2216 ms | 1860 ms | Pass |
| Check box | 3199 ms | 1986 ms | Pass |
| Fill and recheck | 3384 ms | 2178 ms | Pass |
| Rejected fill | 3524 ms | 3049 ms | Pass |
| Read previous write | 3561 ms | 2026 ms | Pass |
| Rejected checkbox | 4964 ms | 2746 ms | Pass |

[Download the timing data for all four batches](voice-latency.csv). All batches used
identical audio hashes, the same model, and the same approval and trace criteria.
The original harness used the provider's default acoustic turn detection. The normal
launcher previously defaulted to semantic turn detection. The comparison measures
the harness, so individual desktop timing may differ.

| Batch | Trace passes | Early audio | Median first tool | Median result | Median answer |
|---|---:|---:|---:|---:|---:|
| validated | 11/11 | 6 | 1,680 ms | 2,662 ms | 3,199 ms |
| rapid260 | 10/11 | 0 | 911 ms | 1,749 ms | 2,110 ms |
| direct260 | 9/11 | 0 | 956 ms | 1,903 ms | 2,364 ms |
| fast260 | 11/11 | 0 | 903 ms | 1,561 ms | 1,996 ms |

- The new runs used a 260 ms silence threshold, minimal reasoning effort and instructions
  to call tools without narration. A fallback omits provider-tagged commentary. It triggered
  once in `direct260` and zero times in `fast260`. The final run generated no introductions.
- The first iteration guessed a stale field ID before recovering. The second rejected two
  requests that mixed a label with an ID. The trace checker counted these retries as failures.
  The last version verifies that both identifiers refer to the same control before acting.
  It can also use an exact unique label without an initial snapshot.
- The two later batches overlapped, including the Calculator focus test. A separate isolated
  Calculator replay passed with a 1,956 ms answer. The full-run timings above are unchanged.
  Other tests ran concurrently. These are short samples with variable service latency.
- The shorter pause may interrupt slower speech. Pass `--turn-detection semantic_vad`
  for longer conversational turns. Minimal reasoning applies to the whole Realtime 2.1
  mini session when these tools are offered. Complex reasoning was outside this benchmark.

## Original integration results

| Batch | Trace passes | Median last tool result | Median post-tool audio |
|---|---:|---:|---:|
| baseline | 8/11 | 3034 ms | 3444 ms |
| after | 9/11 | 2899 ms | 3258 ms |
| final | 6/11 | 2230 ms | 2683 ms |
| revised | 10/11 | 2522 ms | 3017 ms |
| validated | 11/11 | 2662 ms | 3199 ms |

The tags above are chronological. The last batch is `validated`. The [trial data](integration-voice-trials.csv) includes earlier iterations and matching audio hashes.

| Task | Baseline trace | Latest trace | Baseline reply | Latest reply |
|---|---|---|---:|---:|
| List tools | Pass | Pass | 2155 ms | 2960 ms |
| Store and verify | Pass | Pass | 3487 ms | 2682 ms |
| Read empty key | Pass | Pass | 3394 ms | 3440 ms |
| Volume | Pass | Pass | 2894 ms | 1929 ms |
| Mute state | Pass | Pass | 1877 ms | 1818 ms |
| Calculator focus | Fail | Pass | 5995 ms | 2216 ms |
| Check box | Fail | Pass | 3652 ms | 3199 ms |
| Fill and recheck | Pass | Pass | 3163 ms | 3384 ms |
| Rejected fill | Pass | Pass | 3906 ms | 3524 ms |
| Read previous write | Fail | Pass | 3444 ms | 3561 ms |
| Rejected checkbox | Pass | Pass | 4576 ms | 4964 ms |

In the last full run, all 11 spoken outcomes agreed with the requested checks. One explanation
of a rejected checkbox was imprecise. Jarvis correctly said it had failed the check but
speculated about the label. In the baseline, six cases passed both trace and spoken review.
Two of the eight trace passes had contradictory answers about an empty key and a rejected
checkbox. The three trace failures were stale Calculator focus, a label-only check and lost
scratchpad state.

Median time to the first sound, which sometimes included filler, rose from 1.33 to 1.40 seconds.
Median post-tool audio improved by 245 ms. The slowest post-tool answer in the last full
batch was the rejected checkbox at 4.96 seconds. The model occasionally transcribed “Mac’s”
as “max” but still used the correct audio status tool.

## What ran

Each case opened a fresh Jarvis voice session with the configured OpenAI Realtime model
`gpt-realtime-2.1-mini` and Marin voice. macOS Samantha synthesized the commands. The test
trimmed trailing silence and streamed the same 24 kHz audio through Jarvis’s microphone
protocol in 20 ms frames. The comparison checks matching audio hashes. The test captured
response audio events and reviewed final transcripts. No physical speaker, microphone,
wake word, room noise or human reaction time was involved.

All three tool families were available together. Jarvis chose the tools and arguments.
An in-memory client supplied click replies for one matching operation per case, limited
to the demo server, Calculator, or a disposable Chromium form. The form intercepted
requests locally and counted actual edits. Mac volume and mute were only read.
Calculator briefly received focus. The revised harness checked focus independently via
Launch Services and restored the previous app if Calculator was still in front.

The MCP test used real stdio processes. The demo database was temporary and shared across
voice sessions in a batch. No external MCP service, personal clipboard or Shortcut was used.
The form intentionally rejected London and one checkbox change. Catching a rejected change
without repeating it counts as a success.

## Scoring

The trace check requires the expected operation and evidence. A checkbox label alone fails.
The explicit second field check needs a read-only check and exactly one edit. A storage test
requires a single MCP invocation with the correct key and value and matching readback.
The separate recall test requires the saved value in a later request. Spoken accuracy also
requires a correct, unambiguous answer consistent with the observed state.

Times start when the last command audio frame was sent. The tool metric ends at the last
tool result, including any redundant attempts. The reply metric ends at the first audio
after the last result. An earlier acknowledgement can make first audio faster. These
measurements include model, network and tool time and exclude initial connection, command
duration and human approval time.

## Reproduce

On a Mac with the project's voice, browser and MCP extras, Chromium, Samantha and
`OPENAI_API_KEY` available, run the following from the repository root. Live trials incur
provider charges and briefly bring Calculator to the front. Use a fresh tag for each run.

```bash
PYTHONPATH=brain:. .venv/bin/python -m tests.live.integrations_voice sample
.venv/bin/python scripts/report_integrations_voice.py sample
```

The report accepts multiple tags to compare recordings. Inspect the replies in the ignored
`tests/live/results/integrations` directory alongside the trace scores. For a retention-only
trial pass both case IDs, in order, after the tag (`2 10`).

## Changes driven by the traces

- The original demo forgot every value on process exit. It now uses a private, temporary
  SQLite database for the lifetime of the launcher. A verified server write still only
  proves the configured readback at that time.
- The model guessed tool names and argument keys, confused an empty read with an unverified
  action and sometimes requested another read after the first one matched. Small catalogs
  now expose a bounded set of allowed names, verification argument hints and explicit
  readback evidence. Unknown discovery names return the allowlisted catalog. Missing required
  fields stop dispatch. Read-only results are identified separately and still need approval.
- The long-lived Python process saw stale app focus. A fresh process saw Calculator in front.
  Servicing Cocoa activation events before reading the foreground bundle fixed this mismatch.
- One correct checkbox result rested entirely on its always-visible label. The verifier now
  requires the actual checkbox state to change even if the model also requests a text check.
  Field results point to the read-only recheck tool. A bad text selector now times out in
  1.8 seconds. One intermediate run spent over 20 seconds trying two invalid selectors.
- Some requests still start with a spoken acknowledgement. Reported post-tool audio excludes
  these acknowledgements. The short trials measure typical behavior on these recordings only.

## Trial notes

The initial three MCP requests pointed to the wrong fixture path in the harness. They were
excluded and repeated after correcting it. The baseline includes the original six Mac and
browser cases, the corrected three MCP cases, a separate retention test seeded by another
successful write, and a rejected-checkbox test. The first Calculator run recorded a failed
focus check and closed before the last spoken transcript completed. Later runs waited for
audio completion. The latency comparison includes failed attempts, so a fast failure can
reduce the median. Some runs overlapped other automated checks. The small samples do not
establish a general success rate or a statistically significant speedup.

## Checkbox follow-up

After the last full batch, the verifier began returning the observed checked state alongside
any text match. The first follow-up caught an empty optional URL causing an unnecessary
validation failure. The browser now accepts empty optional expectations as omitted. Both
recordings then passed again, with one actual edit per trial and a separate read-only check.
Post-tool audio began at 2,868 ms for the accepted change and 3,644 ms for the rejected one.
These two replays are separate from the eleven-case comparison.
