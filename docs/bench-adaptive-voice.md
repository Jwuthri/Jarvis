# Adaptive hybrid voice

[Full 200-case results](adaptive-voice-results.csv) · [Matched follow-up](adaptive-voice-retest.csv) · [Previous three-profile benchmark](bench-qwen-voice.md)

## How to use it

In Hybrid, Qwen3-ASR transcribes audio locally. A pause of 240 ms starts a speculative transcription and read-only parsing. Jarvis waits for the final endpoint and reuses the result only if the trimmed audio still matches exactly. It discards a stale preview if you continue speaking. This overlaps recognition with silence. It does not provide a continuous word stream. Existing warm speech engines, parallel independent reads and streaming Qwen3-TTS Ryan remain in use.

- Ask “What is eighteen times three?” for an exact local calculation. Only single operations and supported conversions with integer answers qualify. Explicit short reads can skip model planning and still pass through tool permission and verification checks.
- With GPT-6 Luna selected, ordinary requests go to Luna. “Think carefully” or an explicit trade-off analysis can select GPT-6.1 Terra. These are English phrase rules. Either model may retry once on the other after selected transient errors before any text is streamed. Both use OpenAI and have different prices.
- Begin with “Answer locally” for local Qwen3.5-4B inference without tools for the rest of the live session. The chat model runs with the vision adapter disabled. Missing local weights do not trigger cloud fallback. The command depends on correct recognition and applies to the local speech pipeline. It cannot recall earlier requests or change other services such as running jobs. For sensitive material, enable **All on this Mac** before speaking.
- Enable `--assistant`, memory and workspace MCP in a regular chat. Repeat a successful read-only workflow across three turns. For example, say “Run a workflow to read my local venue and budget notes. Tell me both values.” Once prompted, say “Save the suggested skill as weekend” and inspect the approval. Use “List my saved skills,” “Show my skill called weekend,” “Run my saved skill called weekend” or “Delete my skill called weekend.” Save, run and delete require approval. Replay also uses normal workflow checks.

Skills accept two or three distinct unconditional workspace reads from notes, mail, calendar, Drive or Notion. Before approval the learner stores a hash and count in projects.json. The proposed plan stays in memory. Saved skills store the approved queries and names, without the retrieved content. Replays revalidate tool availability and read-only status. No generated code or writes are learned.

## Full run before follow-up fixes

On a 48 GiB M5 Pro, 182/200 passed (91%). All 100 original audio hashes matched the earlier Hybrid run. The original set scored **92/100** with 2.981 s median and 14.215 s p95, down from 93/100 with 2.713 s and 4.777 s. The new set scored **90/100** with 1.963 s median and 4.178 s p95. Different concurrent load and the mix of tasks limit comparisons.

| Scenarios | Passed | Median first audio | p95 |
|---|---:|---:|---:|
| All | 182/200 | 2.385 s | 6.876 s |
| Arithmetic and conversions | 20/20 | 0.862 s | 3.538 s |
| Private local answers | 13/15 | 1.815 s | 2.900 s |
| Advanced reasoning | 9/10 | 1.871 s | 2.643 s |
| Single note | 10/15 | 2.282 s | 3.655 s |
| Paired notes | 10/10 | 1.709 s | 4.178 s |
| Memory | 10/10 | 2.239 s | 4.137 s |
| Skill operations | 18/20 | 2.933 s | 5.407 s |

All 45 calculation, private and advanced commands took their expected routes. Correct routing alone does not count as a pass. There were 201 matched previews across 200 trials including follow-up speech, 162 top-level tool calls and eight above the scenario budgets. Median first proposal was 1.236 s. Median and p95 final response events were 3.716 s and 11.580 s.

The batch took 418.1 s and used 386.2 CPU seconds (92.4% of one core on average). Process-tree RSS averaged 4,162 MiB and peaked at 6,225 MiB. MLX peaked at 7,117 MiB. These measure overlapping memory and should not be added. Estimated metered inference cost was **$0.018348** or **$0.009174 per 100**. The shared usage meter covers concurrent sessions, so per-trial cost deltas cannot be summed. Energy and GPU utilization were not measured.

## What failed

- 20, 22 and 41 misheard repository names. 122 heard “coal” for “cold.” 183 split “called Travel” into a separate command, and 198 heard “Orin” for “orange.” Neither deletion went through.
- 38 and 74 proposed an unexpected tool, although the dispatcher saved the right room and deferred the lookup. 43 returned the requested content without the expected draft wording. 99 chose a calendar title instead of the Drive title.
- 50 scheduled the reminder but repeatedly called the notification tool while announcing it, then timed out. Several unrelated tasks also had long waits after tool completion. The longest first answer took 24.125 s. The run does not isolate the cause.
- 148 dropped “note.” 149 and 154 added discovery calls. 153 and 157 returned the right value with different note arguments. 131 answered “Cats” where the check expected “cat.” 139 answered Thursday to “What day follows two days after Monday?” where the fixture expected Wednesday. The strict scores above retain these misses.

## Follow-up

The 72-command matched replay includes every miss, every first answer over five seconds, every single-note and skill scenario, plus controls. All audio hashes matched. Changes included direct speech for short successful note reads and skill confirmations, additional literal note grammar, speaking reminder notifications without a new model turn, approved vocabulary for local ASR and retaining private mode across reconnects.

| Same 72 commands | Before | Follow-up |
|---|---:|---:|
| Passed | 54/72 | 58/72 |
| Median first answer | 3.240 s | 2.494 s |
| p95 first answer | 14.869 s | 7.554 s |
| Skill median | 2.933 s | 1.675 s |
| Luna responses | 118 | 75 |
| Tool proposals above budget | 8 | 3 |

Cases 38, 50, 153 and 157 passed on replay. No prior pass flipped to failure. Case 38 also depends on model variability. The reminder now used one scheduling call. The note median improved from 2.282 s to 1.624 s, but its p95 worsened from 3.655 s to 10.798 s. CPU averaged 101.8% of one core over 144.1 s. Peak RSS was 5,557 MiB, peak MLX 7,116 MiB and the batch cost estimate was $0.002815. The first run had 71 timed answers on this subset and the replay had 72. Load varied, including other development work on the Mac. Selection of slow trials favors improvements on replay. These figures do not estimate a new 200-case score. A final compatibility adjustment preserved case in the original note grammar.

Skill operations in the suite use seeded state to isolate run, save, delete, refusal and missing-skill behavior. A separate [skill cycle](../tests/live/skill_cycle.py) started from an empty store and used four real sessions and five spoken commands. Jarvis suggested a skill on the third successful pair, accepted “Save the suggested skill as weekend” after approval, then retrieved both values in a new session. This path used no metered model inference.

## Reproduction

The harness uses the real Jarvis Session, Qwen3-ASR 0.6B, Qwen3-TTS 0.6B CustomVoice Ryan, live model calls, 600 ms endpoint silence and recorded macOS Samantha input paced in 20 ms frames. The original browser cases 7 and 11 intentionally use identical speech against different page behaviors. The suite has 200 scenarios and 199 unique recordings. Up to four workspace sessions run alongside a serial integration lane. The tool environment includes real local MCP, temporary notes and memory, isolated browser pages, macOS Calculator and public lookups. Private-service data, approvals and playback acknowledgements use fixtures. This tests synthesized speech through Jarvis, without a physical microphone, speakers or personal accounts.

Latency starts at the end of the recorded command and ends at the first audio after tool results, or the first audio for no-tool answers. The STOP trial and the reminder timeout did not have a qualifying final-answer time in the full run. The median and nearest-rank p95 cover 198 timed answers, including incorrect ones. Model names in the CSV identify the configured default. The routes column lists actual choices. Use fresh tags, a working OpenAI key, installed models and the Mac permissions described in the README. These commands incur usage charges.

```sh
export PYTHONPATH=brain:.
.venv/bin/python -m scripts.measure_voice mybatch {1..200} --profile hybrid --local-silence-ms 600
.venv/bin/python -m scripts.report_voice_profiles mybatch --ids {1..200} > mybatch.csv
.venv/bin/python -m tests.live.skill_cycle mycycle
```
