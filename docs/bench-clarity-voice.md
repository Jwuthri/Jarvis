# Hybrid voice recognition and latency

Jarvis passed **191 of 200** scenarios, up from 182 on the previous full run. The median wait fell by 285 ms. The slowest 5% of replies did not improve as a group. [Matched results with transcripts](clarity-voice-results.csv) include both complete batches and the original strict scores.

## Full runs

| Measure | Previous hybrid | New hybrid |
|---|---:|---:|
| Task accuracy | 182/200 (91%) | 191/200 (95.5%) |
| Normalized word errors | 43/2,033 (2.12%) | 40/2,033 (1.97%) |
| Exact normalized transcripts | 171/199 | 174/199 |
| Median first answer | 2.385 s | 2.100 s |
| p95 first answer | 6.876 s | 6.899 s |
| Median final response event | 3.716 s | 3.369 s |
| p95 final response event | 11.580 s | 11.083 s |
| Median first tool proposal | 1.236 s | 1.183 s |
| Top-level tool calls | 162 | 158 |
| Proposals above scenario budgets | 8 | 5 |
| Luna / Terra responses | 272 / 10 | 192 / 10 |
| Estimated API cost | $0.018348 | $0.015773 |
| Cost per 100 commands | $0.009174 | $0.007887 |
| Wall time | 418.1 s | 401.5 s |
| Process-tree CPU seconds | 386.2 | 417.6 |
| Mean CPU (100% per core) | 92.4% | 104.0% |
| Sampled peak process-tree RSS | 6,225 MiB | 2,460 MiB |
| Peak MLX allocations | 7,117 MiB | 7,215 MiB |

The [previous full run](bench-adaptive-voice.md) predates its 72-case follow-up fixes. Those fixes are included here. This comparison measures the combined changes. The cost meter estimates model inference from reported usage. It excludes electricity, local inference and other services. macOS residency varies with memory pressure. RSS is sampled about every half second and overlaps MLX memory. The lower RSS does not establish a smaller model footprint.

## Changes and evidence

- The same 600 ms pause threshold preserved all recordings. Testing shorter thresholds on the input audio split 10 commands at 500 ms, 13 at 440 ms and 29 at 360 ms.
- Qwen3-ASR gets 120 ms of zero padding from already elapsed silence. For an incomplete local note question Jarvis checks the original quiet ending for a missing “note” and requires the rest of the question to match. It reuses provisional recognition only for identical input. No provisional action runs.
- Direct memory searches, deferred local lookups and explicit Drive-title/calendar-room requests avoid model planning. Single matching facts and short verified results can be spoken directly. Ryan streams smaller audio chunks. The median for single notes fell from 2.282 s to 0.973 s, and for memory searches from 2.239 s to 0.800 s. All 25 passed. Private answers all passed, though their median rose from 1.815 to 2.860 s.
- The first 100 scenarios passed 93/100, the second 98/100. Word accuracy and task accuracy differ. Case 131 still passed with “miau” for “meow.” The recognition improvement is three fewer word edits on this particular set.
- Cases 170–172 took 16–18 s to reach audio during substantial competing load. Sessions share one TTS engine, which serializes synthesis. These measurements include contention and do not isolate its cause. No unrelated processes were stopped.

## Remaining full-run failures

| Cases | Observed behavior |
|---|---|
| 6 | The Mac focus check failed. Jarvis reported the mismatch and rechecked it. |
| 20, 22, 41 | Repository names were misheard, including CPython as Python and VS Code as Scope. A correct branch name for the wrong repository still fails. |
| 33 | The local draft had an extra “Draft:” prefix. Nothing was sent. |
| 95, 96 | A single proposed MCP call was rerouted to the correct workflow. The copy succeeded and the missing source caused no write. Both failed the original proposal check. |
| 139 | Thursday is a plausible reading of “What day follows two days after Monday?” The check expects Wednesday. |
| 198 | “Orange” was transcribed as “Orin.” No skill was deleted. |

The five over-budget calls were one extra verification on case 6 and four discovery calls across cases 29, 32 and 37. A proposal budget measures tool use independently of task success. The explicit second verification in case 8 is required.

## Follow-up

The [48 matched replays](clarity-voice-retest.csv) cover every miss, all cases above the tool budget, all first answers over eight seconds and additional controls. The same recordings improved from **39/48 to 43/48**. No passing case regressed. Median answer latency fell from **2.688 to 1.737 s** and p95 rose from **16.045 to 24.200 s**. Cases 41, 43 and 52 had long waits after their tools completed. This subset deliberately includes outliers. The estimate for the entire follow-up was $0.001354, with 85% average CPU, 3,139 MiB peak RSS and 7,121 MiB peak MLX.

- Over-budget proposals fell from five to one, total tool calls from 51 to 47, and cloud responses from 68 to 36. The remaining extra call was calendar schema discovery on case 14.
- Cases 33, 95, 96 and 198 recovered. Jarvis strips a model-added draft prefix only when the rest matches the dictated text. Explicit single-word replacements and complete note-copy plans use configured operations with permission and verification intact. Missing sources skip writes.
- For an unknown saved skill in a run or delete request, Jarvis can decode the same audio again with the original quiet ending. The second transcript must identify an existing skill, agree on the verb and share the first two letters. The named approval still gates the action. Case 198 used a temporary skill and simulated approval.
- Standalone app focus checks now report the built-in verification directly. The Mac still failed to bring Calculator to the front in this test. Explicit rechecks remain available.
- Each voice keeps a small in-memory cache of completed fixed acknowledgements, with no user or tool content. The six background lookups reached first audio in 0.47–1.01 seconds on replay. The recordings ran under varying load, so these changes cannot be attributed to caching alone.

A final [seven-command check](clarity-voice-check.csv) included case 14 after adding a direct route for explicit calendar-room requests. All seven passed with seven tool calls, no excess proposals and $0 metered inference. Median first audio was 3.405 s and p95 was 6.421 s. Direct location replies require exactly one event and a short, plain location. The focused unit run passed 409 tests and 42 subtests.

## Method

Recorded macOS Samantha commands played at microphone speed through real Jarvis sessions on a shared 48 GiB M5 Pro. The [original setup](bench-adaptive-voice.md) used the same 200 scenarios and local Qwen3-ASR, GPT-6 Luna with adaptive routing, and local Qwen3-TTS Ryan. The harness verified all source hashes. Two checkbox cases intentionally share one recording and use different page behavior. Local MCP, browser, macOS actions and model inference ran live. Private services and accounts used fixtures, and approval clicks and playback acknowledgements were simulated. There was no physical microphone test.

Timing starts at recording end and uses the first audio after tool results, or first audio on no-tool turns. The STOP case has a separate 542 ms cancellation measurement. There were 199 timed answers versus 198 previously. Word errors use normalized edit distance, excluding the STOP case with a second utterance. Only three fewer word edits were observed. The test set was used during development and does not establish generalization to other voices or rooms.

The follow-ups are separate measurements. The final changes have not had another complete 200-case replay. To reproduce with fresh tags and working model credentials, run these paid trials on a Mac with the required permissions.

```sh
export PYTHONPATH=brain:.
.venv/bin/python -m scripts.measure_voice nextbatch {1..200} --profile hybrid --local-silence-ms 600
.venv/bin/python -m scripts.report_voice_profiles nextbatch --recognition --ids {1..200} > nextbatch.csv
```
