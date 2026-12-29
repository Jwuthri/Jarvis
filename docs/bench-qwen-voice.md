# Jarvis voice replay with Qwen3-TTS Ryan

The [300 original trials](qwen-voice-results.csv) used 100 identical recordings per configuration on a 48 GiB M5 Pro. Hybrid scored one pass below cloud at 2.83% of its estimated inference cost. Cloud had the shortest wait for audio. On-device inference avoided metered inference charges but the slowest 5% of answers took roughly 15 seconds or longer to start. One trial per case cannot establish a reliable difference of one percentage point.

## Full-suite measurements

| Profile | Passed | Median first answer | p95 | Median final response event | p95 | Estimated USD |
|---|---:|---:|---:|---:|---:|---:|
| Cloud | 94/100 | 1.733 s | 2.552 s | 2.439 s | 3.836 s | 0.417173 |
| Hybrid | 93/100 | 2.713 s | 4.777 s | 4.097 s | 8.079 s | 0.011812 |
| Local | 89/100 | 4.730 s | 15.094 s | 7.980 s | 18.621 s | 0 |

| Mac resource | Cloud | Hybrid | Local |
|---|---:|---:|---:|
| Elapsed batch time | 218.5 s | 212.5 s | 315.7 s |
| CPU seconds | 37.9 | 161.4 | 271.2 |
| Average CPU, 100% per core | 17.4% | 76.0% | 85.9% |
| Peak process-tree RSS | 676 MiB | 3,729 MiB | 3,430 MiB |
| Peak MLX allocations | — | 3,831 MiB | 8,392 MiB |
| Median first tool proposal | 977 ms | 1,399 ms | 1,940 ms |
| Cancellation, case 46 | 915 ms | 626 ms | 638 ms |
| Normalized word errors / 1,174 | 3 | 27 | 27 |

RSS and MLX are different views of unified memory and must not be added. Sampled RSS misses some Metal allocations. Local had the largest MLX footprint. CPU includes the runner and reaped children. The sampler polled every half second. One batch ran at a time with a serial integration lane alongside up to four workspace sessions sharing inference. Some unit tests and temporary dependency setup overlapped local. These are concurrent-load timings. Energy, GPU utilization and provider compute were not measured.

## Model roles and method

* Cloud used OpenAI gpt-realtime-2.1-mini with Marin and 260 ms server VAD. Hybrid used Qwen3-ASR 0.6B, OpenAI gpt-6-luna, and Qwen3-TTS 0.6B CustomVoice 8-bit Ryan. Local replaced Luna with MLX Qwen3.5-4B 4-bit. Both used a 600 ms local pause threshold and streamed neural synthesis. All 200 local-speech logs identify Ryan.
* The saved online screen-control decision model is GPT-6 Luna. Offline mode selects selfjev-4b-vision. The SelfJev adapter is installed but chat switches it off. This replay instantiates Jarvis sessions without the live screen-control decision loop. None of the scores measures the separate SelfJev gate.
* Real-time microphone frames came from the original synthetic macOS Samantha commands. SHA-256 matched across all three profiles. Local speech resampled them from 24 to 16 kHz. No physical microphone or human listener was involved. Playback and approval clicks were simulated. Real Chromium, MCP, Calculator and Mac status were exercised, with temporary notes and private-service fixtures. GitHub and OpenAI docs still used public network requests in local mode.
* Timing starts at end of command. The first answer is audio after the final tool result, or first audio for a tool-free reply. The final response event marks generation completion and can include a notification. It excludes playback time. All profiles produced first audio for 99 commands, including wrong answers. Local case 40 timed out after starting speech, leaving 98 clean completions. Cancellation was measured separately. Percentiles use nearest rank. Word errors exclude cancellation and use the existing normalization.
* Session costs use repository pricing and reported usage, including caching. They exclude power, SaaS charges, retries outside each batch and any unreported billing. Per-case meter deltas overlap. The earlier [comparison](bench-voice-profiles.md) used different pause settings and code, so a change in score or latency cannot be attributed solely to switching voices.

## Failure review

| Group | Cloud | Hybrid | Local |
|---|---:|---:|---:|
| Mac, MCP and browser | 10/11 | 11/11 | 10/11 |
| Workspace | 21/22 | 20/22 | 19/22 |
| Workflows and safeguards | 14/17 | 15/17 | 14/17 |
| Memory | 20/20 | 19/20 | 19/20 |
| Defer and resume | 10/10 | 9/10 | 10/10 |
| Background | 10/10 | 10/10 | 9/10 |
| Advanced workflows | 9/10 | 9/10 | 8/10 |

* Cloud missed 2, 32, 37, 40, 42 and 100. Case 2 verified the write, then described cancellation of a redundant read without reporting the successful change. Case 10 confirmed the value persisted. In 42 the note name was misheard. In 100 Jarvis gave the subject instead of the sender.
* Hybrid missed 20, 22, 36, 41, 64, 74 and 96. Local missed 2, 20, 22, 32, 40, 41, 50, 66, 87, 92 and 97. Both heard python/python and Microsoft/Scope for different requested repositories. A valid response from the wrong repository is still a failure. “Node” for “note” and “T” for “tea” also caused local misses.
* Scoring includes tool selection and spoken wording. Hybrid 36 returned both correct values after routing discovery into a workflow. Local 50 delivered the reminder but only said “Done.” Local 92 returned both values with separate calls. They remain strict failures. No pass criteria were changed.

## Follow-up


The [matched follow-up](qwen-voice-retest.csv) covers IDs 2, 19–23, 32, 36, 40, 41, 64 and 74. These include previous failures and controls. Each column below uses the same recordings. Results on a small selected set can vary with model sampling and contention.

| Profile | Strict passes before → after | Median first answer before → after | Remaining failed IDs |
|---|---:|---:|---|
| Cloud | 9 → 11 of 12 | 2.101 → 2.173 s | 32 |
| Hybrid | 6 → 8 of 12 | 2.718 → 2.886 s | 20, 22, 41, 74 |
| Local | 6 → 7 of 12 | 3.341 → 7.276 s | 2, 20, 22, 32, 41 |

The smaller batches did not demonstrate a median latency improvement. The original local 40 timeout had an early first response, while the retry delivered the full answer. No previously passed case failed in the matched three-profile retry. The original 100-case results remain the headline scores.

* Memory ranking now prefers literal hits and also matches English consonant-y plurals. The new unit test checks this directly. Hybrid 64 answered correctly on replay without calling memory search, so that pass cannot be attributed to the ranking change.
* Explicit, configured single and paired note reads can enter the normal tool approval path directly. The two-note workflow in hybrid 36 passed. A request heard as “node” still cannot take this shortcut.
* Automatic write verification is clearer in MCP descriptions. A stopped workflow identifies any already verified changes. Cloud 2 passed and local 2 still proposed an extra read.
* An explicit “deferred … for later” note lookup now routes to an approved deferral. The initial hybrid replay saved the right checkpoint but said it resumed the job. The subsequent [confirmation checks](qwen-voice-confirmations.csv) used the actual tool result to say “Saved for later” or “Reminder set.” Both reminders were delivered. Both lookups saved the requested bookmark without a network read. Hybrid 74 still fails the strict check because the initial proposal was resume_lookup. Local passed both checks.
* An additional hybrid trial swapped in Whisper large-v3-turbo with the same Qwen3-TTS voice. It passed 8/12, matching Qwen3-ASR. It had 5 versus 9 word errors in 150 words and 3.101 versus 2.886 seconds median latency. It failed all four GitHub checks in the subset, including the previously correct 23. This run included the final confirmation change. The temporary Whisper runtime was removed.
* In total, 52 additional replays cost approximately $0.0496, bringing the estimate for the 352 trials to $0.4786. The focused unit runs passed 144 tests and 23 subtests.

## Reproduction

Use the environment and prerequisites in the earlier comparison, plus the installed Qwen3-TTS CustomVoice 8-bit weights. The tests use paid APIs. Use fresh tags. These commands run the current implementation, which includes fixes made after the full batches.

```sh
export PYTHONPATH=brain:. HF_HUB_OFFLINE=1
unset JARVIS_REPLAY_ASR
for p in cloud hybrid local; do
  .venv/bin/python -m scripts.measure_voice "ryan-$p" {1..100} --profile "$p" --local-silence-ms 600 || break
done
.venv/bin/python -m scripts.report_voice_profiles ryan-cloud ryan-hybrid ryan-local > /tmp/ryan-results.csv
```

To reproduce the recognizer diagnostic, install the optional mlx-whisper runtime in an isolated environment and use JARVIS_REPLAY_ASR=whisper-large-v3-turbo on the hybrid subset. Supply the identical case IDs to the report with --ids.
