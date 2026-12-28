# Speech recognition and tool use

[Per-command comparison](speech-voice.csv) · [Previous routing experiment](bench-routing.md)

Two complete replays used the same 100 audio files as the previous benchmark. The report checks every audio hash across runs. Each trial streams recorded macOS Samantha speech into a fresh Jarvis session with live OpenAI Realtime inference. Playback and approval clicks are simulated. Browser, macOS, local MCP, public GitHub and OpenAI docs actions run against real tools. Private connectors use staged data and notes and memories are isolated. This measures one synthetic voice in clean audio. Room noise, microphones, other accents and physical speaker delay are outside this test.

## Results

| Metric | Prior routed100 | First speech100 | Second speechfinal |
|---|---:|---:|---:|
| Strict passes / 100 | 87 | 90 | 91 |
| Exact normalized transcripts / 99 | 93 | 97 | 98 |
| Word errors | 9 (0.77%) | 2 (0.17%) | 1 (0.09%) |
| Model tool proposals | 115 | 112 | 108 |
| Proposals above allowance | 16 | 13 | 11 |
| Suppressed as duplicates | 3 | 3 | 3 |
| Median first call (ms) | 906 | 978 | 909 |
| Median answer (ms) | 1,707 | 1,826 | 1,762 |
| p95 answer (ms) | 2,385 | 2,899 | 2,604 |
| STOP (ms) | 1,014 | 856 | 1,006 |
| Background cases passed (81–90) | 8 | 5 | 9 |
| Notices delivered (81–88) / 10 | 10 | 10 | 9 |
| Median last notice when delivered (ms) | 1,337 | 1,458.5 | 1,431 |

The second replay improved strict accuracy by four points against baseline. Median and tail latency increased by 55 ms and 219 ms. The sample cannot establish a consistent speedup or isolate the effects of individual changes.

- Strict passes use the existing scenario checks, including required tool names, state and response content where specified. A routed action can succeed and fail its tool check.
- Word error rate counts insertions, deletions and substitutions against the fixture text after Unicode normalization, case folding, punctuation removal and joining spaced acronyms of three or more letters. The transcript for 46 contains the interruption, so recognition covers 99 commands and 1,174 words. Audio reasoning and the separate transcript can disagree.
- Calls count model proposals, including suppressed attempts. The extra-call estimate allows one top-level call, two for independent verification in 8, and zero for clarifications 44–45. Workflows count once. Recovery can legitimately exceed this allowance and an unnecessary step inside a workflow can escape it.
- Latency runs from speech end to first answer audio after the last tool, or first audio for a direct answer. Includes failures. The p95 uses nearest rank. STOP measures cancellation from the end of the interruption to the last tool result. Background notices are separate. These are single runs with variable network and model time. Local tests overlapped part of the second replay.

## Changes and misses

Jarvis supplies capability vocabulary to English OpenAI transcription without private memory or note names. It can disable tools for just the answer after completed actions, preserving follow-up calls for mixed or unfinished work. The first pass exposed an invented page-text check after a successful checkbox click, unnecessary reads before replacements and confusion between background and deferred jobs. We narrowed verification for simple checkbox requests, guarded literal replacements and clarified tool selection.

Nine strict misses remained in the second run.

- 25 added a docs search to a listing. 40 and 92 got the requested values through separate model calls instead of proposing one workflow.
- 32 used an abbreviated note name. 58 and 62 confused personal memory with workspace notes. 86 requested clarification despite a complete note name and never started its lookup.
- 42 transcribed “herb” as “ERB” while the model proposed “verb”. The name check prevented a wrong write.
- 100 retrieved all three sources but reported the email subject instead of its sender.

After the second run we clarified memory selection and literal names, and added a narrow correction for abbreviated local note reads. A separate live replay of all nine misses plus 7, 29, 87 and 99 passed 9/13. Cases 32 and 92 returned correct values with unexpected calls, 86 still asked for clarification, and 42 had a correct transcript but proposed “erb” and was blocked. This shows why transcript accuracy alone cannot predict action accuracy. The selected retests do not replace any full-run scores. The last adjustments have only targeted coverage.

## Reproduce

Use a configured Mac with the live provider key and test dependencies. This uses paid inference and can change app focus. Use a fresh tag for each replay. The raw trials under `tests/live/results/integrations` are local.

```sh
PYTHONPATH=brain:. .venv/bin/python -m tests.live.workspace_voice myrun {1..100}
PYTHONPATH=brain:. .venv/bin/python -m scripts.report_speech_voice myrun > /tmp/myrun.csv
```

Pass multiple tags to the report to check matching audio and compare complete runs.
