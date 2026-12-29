# Jarvis voice profiles on Apple M5 Pro

The [case-level results](voice-profiles.csv) use the existing 100-command suite and its original pass criteria. Each row includes the source recording hash, tool proposals, timing, errors and verdict. The [targeted replay](voice-profiles-retest.csv) is separate. A single pass through each configuration measures this workload on this Mac. Small differences can vary between runs.

## Results

Cloud had the most passes and fastest responses. Hybrid cut estimated inference charges by 97.3% with eleven fewer passes. Local avoided metered inference charges, with the largest memory footprint and the longest tail latency.

| Profile | Passed | Audio samples | Median | p95 | Pass-only median | First tool median | STOP | USD per 100 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Cloud | 91 | 99 | 1.841 s | 2.585 s | 1.785 s | 991 ms | 850 ms | 0.423488 |
| Hybrid | 80 | 97 | 2.683 s | 4.775 s | 2.682 s | 1,058 ms | 261 ms | 0.011554 |
| Local | 73 | 97 | 6.245 s | 17.555 s | 6.166 s | 2,963 ms | 892 ms | 0 |

| Profile | Batch elapsed | CPU seconds | Avg CPU | Mean RSS | Peak RSS | Peak MLX |
|---|---:|---:|---:|---:|---:|---:|
| Cloud | 219.4 s | 42.2 | 19.3% | 261 MiB | 646 MiB | — |
| Hybrid | 181.4 s | 69.7 | 38.4% | 1,408 MiB | 1,840 MiB | 1,748 MiB |
| Local | 308.0 s | 171.3 | 55.6% | 4,742 MiB | 5,101 MiB | 6,471 MiB |

| Scenario IDs | Cloud | Hybrid | Local |
|---|---:|---:|---:|
| 1–11 · MCP, Mac, browser | 11/11 | 11/11 | 6/11 |
| 12–33 · Workspace reads and writes | 21/22 | 19/22 | 17/22 |
| 34–50 · Workflows and safeguards | 13/17 | 12/17 | 10/17 |
| 51–70 · Memory | 18/20 | 19/20 | 19/20 |
| 71–80 · Defer and resume | 10/10 | 5/10 | 7/10 |
| 81–90 · Background | 9/10 | 5/10 | 6/10 |
| 91–100 · Advanced workflows | 9/10 | 9/10 | 8/10 |

Jarvis proposed 105, 100 and 108 top-level calls respectively. The counts above the suite's per-command budgets were 8, 3 and 18. A workflow counts as one proposal even with several actions. The median final notice arrived at 1.479 s, 1.228 s and 2.105 s among cases with notifications (12, 11 and 11 respectively).

## What was measured

* On a 48 GiB Mac, the harness streamed the same macOS Samantha recordings in real time through the microphone input of real Jarvis sessions. It simulated playback acknowledgements and approval clicks. This tests the voice pipeline without room noise, a physical microphone, speaker output or human reaction time.
* Cloud used OpenAI gpt-realtime-2.1-mini with Marin. Hybrid used Qwen3-ASR 0.6B on MLX, OpenAI gpt-6-luna and macOS Samantha at 220 wpm. Local used the same ASR and synthesis with Qwen3.5-4B-MLX 4-bit in process, with the decision adapter disabled for chat. The source PCM was 24 kHz, resampled to 16 kHz for local speech. The comparison used 260 ms endpoint silence across profiles. Cloud uses server VAD, local speech uses energy detection. The local fixed-silence fallback normally defaults to 700 ms.
* The three batches ran sequentially. One integration lane ran alongside up to four workspace sessions. On-device inference shares a model and queues requests, so these latencies include contention. A few diagnostic pilots overlapped cloud and unit tests ran during local. This is a load test, and single-user timing can differ.
* The suite exercised isolated Chromium, native Mac status and Calculator, temporary notes and memory, and real MCP calls. Gmail, Calendar, Drive, Notion and Slack used controlled fixtures. Public GitHub and OpenAI documentation requests used the network even with local inference. Only the model inference was fully local.
* Latency starts at the end of the input recording. The answer starts at first audio after the last tool result or first audio for a reply without tools. It includes incorrect replies. Missing answers have no latency sample. The 30-second timeout still fails the task. Percentiles use nearest rank. Background acknowledgements and final notifications are separate. Case 46 measures cancellation from the end of the second command.
* The cost is the Jarvis session meter for each batch at repository prices, including reported token caching. Concurrent per-case deltas overlap and must not be summed. Estimates exclude electricity, external services, pilots and retests, and may omit provider charges such as separately billed transcription or abandoned generations.
* CPU seconds cover the runner and reaped children. Average CPU of 100% equals one logical core. A separate process sampled aggregate resident memory every half second. Shared pages can be counted twice and short spikes missed. MLX peak is allocator memory on the same unified-memory Mac. Do not add it to RSS. Batch duration includes setup and teardown. Provider compute, energy, system-wide services and GPU utilization were not measured.

## Failure analysis

The original scorers were frozen. They check different combinations of tool requests, observed state, approvals and reply wording. A failed scenario can include a successful action. A pass does not guarantee every spoken detail is right.

* Cloud missed 25, 37, 42, 43, 49, 55, 69, 86 and 100. Eight of those had exact normalized transcripts. In 42, Jarvis heard “IRB” for “herb” and safely stopped. In 69 it searched notes instead of memory. In 100 all three reads succeeded, but Jarvis gave the subject instead of the sender. In 37 the router completed the copy, but the original proposal failed the workflow requirement. In 49 the save was correctly declined. The scorer rejected “nothing was saved” because it matched “was saved”.
* Hybrid missed 19, 20, 22, 34, 36, 41, 42, 43, 66, 71, 73–75, 78, 82, 83, 85–87 and 99. For 78 and 86, the lookup notification arrived but Luna returned an empty acknowledgement. In 83 and 85, the lookup succeeded after routing a discovery call. The suite rejects that initial tool choice.
* Local missed 2, 3, 8–10, 19, 20, 22, 28, 32, 34, 36, 40–43, 50, 66, 71, 73, 75, 82, 83, 85, 87, 92 and 97. Cases 8, 9 and 50 timed out. Case 8 repeated a fill without the required tab ID and never edited the page. Case 50 produced audio before timeout. The model answered cases 3 and 10 without checking the server, and requested a redundant read after automatic verification in 2.
* Replaying the local detector alone on each initial recording showed 47 segmentation mismatches at 260 ms, 5 at 420 ms and none at 600 ms. The older hybrid logger retained only the last transcript segment, so word error rates would be misleading. The harness now retains all final segments. Proper nouns and homophones remain difficult even when the sentence stays intact.

## Changes and retests

The first four hybrid requests all failed with HTTP 400. Luna required reasoning effort set to none for tool-enabled Chat Completions. With that change all four passed. The local engine now forks a cached system prefix only for text-only tool prompts. It excludes conversation turns and regenerates the prefix on token changes. In two four-way pilots (12, 27, 52, 81), local passed all four each time and median answer latency fell from 13.42 s to 7.86 s. Both fixes were active in the main comparison. The small pilot does not establish a suite-wide speedup.

The two local-speech profiles were replayed at 600 ms with the same 27 recordings. The set includes all 20 hybrid misses and seven controls. Jarvis can now propose explicit configured read-only MCP key reads and simple background reads directly through normal session checks. A confirmed standalone lookup launch gets a short acknowledgement without another model request. Real notifications still come through the normal delivery path. The browser tool now names the required tab argument, and validation reports missing fields. The local replay also included a personal-memory prompt clarification added after the hybrid replay.

| Matched set | Passes before → after | Median before → after | p95 before → after | Background and resume subset |
|---|---:|---:|---:|---:|
| Hybrid | 7 → 21 of 27 | 2.664 → 2.524 s | 4.775 → 3.523 s | 4 → 10 of 10 |
| Local | 8 → 21 of 27 | 4.463 → 5.391 s | 18.445 → 12.353 s | 6 → 9 of 10 |

All previously passing cases in this subset still passed. Hybrid had 25 timed replies before and 27 after. Local had 27 both times. The background subset covers 78, 81–88 and 90, including a refusal. The 27-case batches cost an additional estimated $0.002124 hybrid and $0 local. Several changes landed together, and smaller batches have different load. These results cannot be extrapolated to new full-suite scores.

Both profiles still missed 20, 22, 41 and 66. For example, the hybrid transcript changed “microsoft slash vscode” to “Microsoft/Scope”, a different repository that also has a main branch. “Tea” became “T”. Hybrid also missed 36 and 74, and local still proposed a redundant verification in 2 and mishandled parallel lookups in 87. The two ungrounded local MCP reads (3 and 10) now executed the approved read and passed.

Two additional [diagnostic series](voice-profile-checks.csv) used the same recordings and the same scorers.

* Local browser 8 and 9 went from 0/2 to 2/2. Improved error wording alone still produced 31 and 27 proposals and zero edits. At 600 ms with an identical invalid-call guard, 9 passed and 8 failed safely after one proposal. For a browser fill missing the tab, Jarvis now accepts an explicit spoken tab ID when the field and value match a whole supported instruction. It still checks the target, asks for approval and verifies the result. The final serial replay recorded exactly one edit per page. Paris persisted and the other page rejected London. Answers began at 5.340 s and 4.424 s.
* Cloud memory 55 and 66–70 went from 4/6 to 5/6, 5/6 and finally 6/6. Prompt changes alone moved failures between cases. In the second retry, 66 copied an existing tea preference into temporary memory while answering a search. A guard now refuses a write for recognized search-only commands with a workspace transcript. The final replay stored the one explicitly requested preference and left all five search stores unchanged. No duplicate write was proposed on that last pass, so a separate unit test exercises the refusal.

These follow-ups establish that the observed paths can succeed. Another matched full run is needed for updated overall scores.

## Reproduction

Use the project Python environment with OpenAI access, the browser and MCP dependencies, SciPy, both MLX models installed and macOS Samantha. These commands make paid calls. Use fresh result tags. In zsh or bash run the batches sequentially.

```sh
export PYTHONPATH=brain:.
export HF_HUB_OFFLINE=1
for profile in cloud hybrid local; do
  .venv/bin/python -m scripts.measure_voice "${profile}next" {1..100} --profile "$profile" || break
done
.venv/bin/python -m scripts.report_voice_profiles cloudnext hybridnext localnext > /tmp/voice-next.csv
ids=(2 3 10 19 20 22 34 36 41 42 43 66 71 73 74 75 78 {81..88} 90 99)
for profile in hybrid local; do
  .venv/bin/python -m scripts.measure_voice "${profile}retry" "${ids[@]}" --profile "$profile" --local-silence-ms 600 || break
done
.venv/bin/python -m scripts.report_voice_profiles hybridnext localnext hybridretry localretry --ids "${ids[@]}" > /tmp/voice-retry.csv
```

For the additional checks, use IDs 8 and 9 with local speech at 600 ms and IDs 55 and 66–70 with cloud. These commands exercise the current code, including changes made after the original measurements. Batch usage and memory samples live under `tests/live/results/integrations`. Raw transcripts and tool payloads remain local.
