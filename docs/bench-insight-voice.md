# 300 hybrid voice scenarios

The [full replay](insight-voice-results.csv) passed **276/300 (92.0%)** by the automated criteria. Two more answers contradicted correct tool output. Counting both as failures gives **274/300 (91.3%)**. This adjustment reflects the two observed discrepancies, not a separate human audit of every reply.

| Baseline | Original 200 | New 100 | Combined |
|---|---:|---:|---:|
| Task passes | 190 | 86 | 276 |
| Timed first answers | 197 | 95 | 292 |
| Median / p95 first answer | 2.647 / 15.285 s | 5.000 / 23.632 s | 3.095 / 15.285 s |
| Median / p95 generation complete | 4.243 / 22.847 s | 7.810 / 19.999 s | 4.826 / 22.540 s |
| Normalized word errors | 39 / 2,033 | 25 / 872 | 64 / 2,905 (2.20%) |
| Exact normalized transcripts | 175 / 199 | 80 / 100 | 255 / 299 |
| Tool proposals / above budget | 154 / 3 | 93 / 1 | 247 / 4 |
| Estimated model spend | $0.013164 | $0.008551 | $0.021715 |
| Wall time | 485.8 s | 343.8 s | 829.6 s |
| CPU time | 469.3 s | 362.1 s | 831.4 s |
| Mean process-tree CPU | 96.6% | 105.3% | 100.2% |
| Peak sampled RSS | 3,136 MiB | 3,164 MiB | 3,164 MiB |
| Peak MLX allocations | 7,281 MiB | 3,825 MiB | 7,281 MiB |

The five deliberate silent cases and three missing answers are excluded from first-answer timing. First audio includes timed-out cases that started speaking. The completion distribution covers 287 error-free replies, which excludes several of the slowest starts. Pause commands reached idle in 541–602 ms. Estimated spend was $0.00724 per 100 scenarios.

| New capability | Automated passes | Median / p95 first answer |
|---|---:|---:|
| Screen changes | 20/20 | 4.609 / 13.060 s |
| Knowledge graph | 16/20 | 3.705 / 11.306 s |
| Conversation and reminder edits | 19/20 | 2.117 / 3.282 s |
| Research | 14/20 | 7.240 / 25.069 s |
| Charts and tables | 17/20 | 7.822 / 25.302 s |

## Failure review

- **10, 24–26** had model or documentation service failures. Case 10 read the correct key but produced no answer. **34** retrieved the right Gmail and calendar data through a rerouted discovery proposal, failing the original workflow check.
- **20, 22, 41, 66, 283** had recognition errors involving CPython, VS Code or tea. A valid branch for a different repository doesn't count. **139** answered Thursday where the test expects Wednesday. The wording admits the Thursday interpretation.
- **208** showed the right delta but described both states as disappearing. **226** found the right path but denied an indirect connection in speech. The automated checks counted both as passes.
- **233–236** saved wrong names or relations in the test graph. **256** lost the plural in “plants.” **271** combined two note names. **279** proposed an individual MCP request instead of the required research tool. It was denied.
- **275–278, 281** exceeded the 30-second deadline. Some panels were already on screen. Case 275 also proposed a duplicate panel. **287** displayed a table but the model returned an empty response.
- The initial runner also marked **257 and 288** wrong. The scorer lowercased only the actual text, causing exact names and days to fail. The CSV applies symmetric normalization to both batches and retains the original recordings. Regression tests reject different names and swapped pairs.

The shared Mac was under memory pressure. In case 157 the tool finished after 2.151 s but first audio arrived after 24.831 s. Some delays were downstream of the tools. The experiment cannot isolate contention, CPU scheduling, network variation or synthesis as individual causes.

## Changes and matched replay

Short key readbacks can now use the returned value locally. Explicit sender and room workflows can go directly to the read-only plan. The speech path uses bounded local replies for numeric rows, graph edges, single screen changes, reminder edits and simple source-labelled note values. These responses still depend on successful tool results. Jarvis reuses speech for fixed acknowledgements, without caching personal results. The graph and reminder recognizer can retry with retained trailing speech. The graph hints contain relationship terms and no test names. GitHub vocabulary hints did not repair the ambiguous repositories and sometimes changed a correct name. Those hints were left out.

The [48-case retest](insight-voice-retest.csv) includes every automated failure, the two speech discrepancies and successful controls. All recording hashes matched. These cases were selected after reviewing failures. They cannot establish a new 300-case score.

| Matched measure | Before | After |
|---|---:|---:|
| Automated task passes | 24/48 | 39/48 |
| Word edits | 25/533 | 17/533 |
| Top-level tool calls | 47 | 48 |
| Median / p95 first answer, 45 with audio in both | 4.183 / 24.223 s | 5.963 / 19.202 s |
| New features only, task passes | 18/32 | 29/32 |
| New features only, median / p95, 31 with audio in both | 4.671 / 25.069 s | 4.403 / 10.421 s |

All 48 generated first audio on retest, with median 6.231 s and p95 19.202 s. The retest took 199.7 s and 182.3 CPU seconds (91.3%), peaked at 1,437 MiB RSS and 3,814 MiB MLX, and cost an estimated $0.00286. It was a separate batch under variable host load. No per-case savings are inferred from overlapping calls.

- The retest fixed cases 208 and 226 in speech. Case 208 now said “Removed Running. Added Passed.” Case 226 read out all four relationships in the path. All four graph edits stored the intended names and relations. The reminder kept “plants” plural. The two-source research results no longer needed a second panel.
- Automated failures remaining on that run were 20, 22, 25, 41, 66, 139, 271, 279 and 283. Case 26 passed the original topic check but gave text-to-speech instead of speech-to-text. Counting that as an error gives 38/48 on review, versus 22/48 with the two baseline speech discrepancies included. The documentation service recovered on some requests, so the improvements cannot all be attributed to code.
- In 279 the recognizer dropped the final “s” of “notes.” Jarvis attempted memory recall before asking about a note despite the local-notes-only request. A final change accepts both forms for explicit lists. A [separate rerun of 279 and 280](insight-voice-scope.csv) passed 2/2 with just the requested research proposal and no read after denial. It cost an estimated $0.000093. This result does not replace either earlier run.

## What ran

The baseline used two consecutive measured batches, IDs 1–200 and 201–300. Each process loaded its own models. The first 200 retained the previous scoring rules and recordings. The second batch used the same engine settings and new, isolated starting states. Two fixes made while the first process ran affected only the earlier MCP key and Gmail/calendar command forms. Neither matches any of the new scenarios.

- The Mac played recordings generated with Samantha at microphone speed into real Jarvis sessions. Qwen3-ASR 0.6B handled recognition with 600 ms endpoint silence. Hybrid routing used GPT-6 Luna, GPT-6.1 Terra for advanced requests, Qwen3.5-4B for explicit local answers and Qwen3-TTS Ryan for speech. The test acknowledges playback and approvals programmatically. It doesn't measure microphone acoustics or speaker playback.
- The original integration checks include real macOS actions, headless browser interaction and MCP calls. GitHub and the documentation endpoint are live. Personal services use controlled accounts. New scenarios use temporary storage, seeded follow-up context and a simulated window reader. They exercise change tracking and permissions without capturing the desktop. The pause cases check silence after recognition, not barge-in during audible playback.
- Timing starts at the end of the recording. The first answer is the first generated audio after tool results, or first audio on a turn without tools. STOP and four intentional pauses are separate. The p95 is the nearest rank. Response completion is a generation event. Word error rate uses normalized token edits and excludes case 46, which has two utterances.
- Up to four workspace sessions share inference engines. Legacy integration trials run alongside them. CPU time includes child processes. CPU percentage uses 100% per core. RSS sums process-tree samples taken roughly every half second. MLX allocations overlap RSS. Combined totals sum time and model estimates, weight CPU by elapsed time and take the maximum memory peaks. These measurements exclude recording preparation. Estimated inference cost excludes electricity, third-party services and local model use. Concurrent scenario cost deltas overlap, so only batch totals count.

## Scenario definitions

| IDs | Focus | Success criteria |
|---|---|---|
| 201–220 | Watching a window | Correct scope, duration, changes versus full history, status, cleanup, no capture on refusal |
| 221–240 | Personal graph | Correct paths in either direction, adjacent relationships, approved edits, absent links and refusal |
| 241–260 | Conversation | Quiet pauses, exact speech replay without tool calls and edits to the same reminder ID |
| 261–280 | Research | Source/value pairs, local notes, cross-service comparisons, unavailable notes and refusal |
| 281–300 | Visual results | Correct chart and table values, selected row and redisplay of the earlier chart |

## Reproduction

On a configured Mac with credentials and permissions, choose fresh tags. These commands incur inference costs. Run the batches sequentially.

```sh
export PYTHONPATH=brain:.
.venv/bin/python -m scripts.measure_voice first {1..200} --profile hybrid --local-silence-ms 600
.venv/bin/python -m scripts.measure_voice second {201..300} --profile hybrid --local-silence-ms 600
.venv/bin/python -m scripts.report_voice_profiles first --recognition --ids {1..200} > first.csv
.venv/bin/python -m scripts.report_voice_profiles second --recognition --ids {201..300} > second.csv
```

For one process, use a single fresh tag with IDs `{1..300}`. Loading the models once changes resource measurements.
