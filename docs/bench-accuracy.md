# Jarvis accuracy on 100 real-app commands

**The target was at least 99 correct actions out of 100. Neither update reached it.** The first combined build reached 98. The follow-up reached 97, or 93 if an extra active Chrome toggle disqualifies a trial. The latter check also gives 93 for the saved build. The follow-up had the most accurate completed replies.

| Same 100 commands, one pass each | Saved build | First combined | Follow-up |
|---|---:|---:|---:|
| Exact presses in order and requested final state | 93 | 98 | 97 |
| Same, excluding extra controls switching on | 93 | 98 | 93 |
| Correct action and accurate acknowledgment under the original rule | 88 | 92 | 95 |
| Correct acknowledgment without extra controls switching on | 88 | 92 | 91 |
| Successful action and acknowledgment in one tool call per step | 83 | 92 | 94 |

Against the saved build, the first combined pass reduced median time to the correct app state from 2.315 s to 2.069 s across 92 matched successes. For the 82 mutually correct replies it went from 3.937 s to 3.468 s. The follow-up changed the voice instructions, reported verified positions, limited claims about toggle effects and recognized Calculator's change from Clear to All Clear when reading the display. On the follow-up, the median time to the requested app state fell 14.9% and the completed correct reply took 16.3% less time than on the reference. These percentages use the original rule. The following tables compare the saved build with the follow-up.

With the stricter extra-toggle check, matched time to a correct state fell from 2.277 s to 1.986 s across 89 pairs (12.8%). Correct reply time fell from 3.938 s to 3.291 s across 82 pairs (16.4%). The stricter score is the more conservative measure of overall action quality.

## Whole-run results

| Out of 100 | Saved build | Final build | Change |
|---|---:|---:|---:|
| Correct final action | 93 | 97 | +4 pp |
| Correct action and acknowledgment | 88 | 95 | +7 pp |
| Clean completion | 83 | 94 | +11 pp |
| Commands requesting another click after the last activation | 3 | 1 | -2 pp |
| Commands using visual pointing | 9 | 1 | -8 pp |

The saved build made 160 decision calls and 120 click tool calls. The final build made 140 decision calls and 111 click tool calls. The harness recorded 112 and 109 requests to the click driver, including blocked attempts.

## Latency on matching commands

| From end of input | Pairs | Saved median | Final median | Median change | Saved p95 | Final p95 | Faster pairs |
|---|---:|---:|---:|---:|---:|---:|---:|
| First model tool call | 100 | 1.184 s | 1.019 s | -13.9% | 1.846 s | 1.728 s | 57 |
| First screenshot | 99 | 0.277 s | 0.245 s | -11.6% | 0.891 s | 0.376 s | 73 |
| Last required press on successful commands | 92 | 2.288 s | 1.928 s | -15.7% | 5.012 s | 2.979 s | 68 |
| Correct app change | 92 | 2.315 s | 1.970 s | -14.9% | 5.046 s | 3.023 s | 67 |
| First tool result | 100 | 2.613 s | 2.256 s | -13.6% | 5.654 s | 2.965 s | 70 |
| First reply audio on correctly acknowledged commands | 85 | 3.274 s | 2.727 s | -16.7% | 6.325 s | 3.542 s | 71 |
| Completed correct acknowledgment | 85 | 3.942 s | 3.299 s | -16.3% | 8.010 s | 4.657 s | 63 |
| Completed reply including errors | 99 | 4.055 s | 3.372 s | -16.8% | 10.352 s | 5.674 s | 74 |

A negative latency change means less time. The first screenshot starts its own timer at capture. The first reply audio is the first audio after a tool result and can include an intermediate reply in a sequence.

## Breakdown

Each arrow goes from the saved build to the final build. Timing cells give matched medians with the pair count in parentheses. Apps, input modes and command types partition the same 100 commands.

| Subset | Commands | Actions | Actions + replies | Correct state | Correct reply |
|---|---:|---:|---:|---:|---:|
| Calculator | 20 | 19 → 20 | 18 → 20 | 2.062 s → 2.016 s (19) | 3.343 s → 3.200 s (18) |
| Finder | 6 | 6 → 5 | 4 → 5 | 2.130 s → 2.165 s (5) | 3.264 s → 3.922 s (3) |
| Google Chrome | 22 | 20 → 22 | 20 → 20 | 2.522 s → 1.698 s (20) | 4.003 s → 3.119 s (18) |
| Preview | 14 | 13 → 14 | 11 → 14 | 2.132 s → 2.007 s (13) | 4.055 s → 3.954 s (11) |
| Safari | 18 | 17 → 17 | 17 → 17 | 2.475 s → 1.927 s (17) | 3.763 s → 3.339 s (17) |
| TextEdit | 20 | 18 → 19 | 18 → 19 | 2.745 s → 1.933 s (18) | 4.163 s → 3.314 s (18) |
| speech | 50 | 43 → 48 | 39 → 47 | 2.699 s → 2.266 s (43) | 4.247 s → 3.639 s (38) |
| text | 50 | 50 → 49 | 49 → 48 | 1.804 s → 1.541 s (49) | 3.388 s → 2.966 s (47) |
| ambiguous | 6 | 4 → 6 | 4 → 6 | 2.731 s → 1.526 s (4) | 4.195 s → 3.236 s (4) |
| dropdown | 6 | 6 → 5 | 4 → 5 | 2.130 s → 2.165 s (5) | 3.264 s → 3.922 s (3) |
| icon | 9 | 9 → 9 | 9 → 9 | 2.392 s → 1.591 s (9) | 4.316 s → 3.191 s (9) |
| sequence | 9 | 7 → 8 | 7 → 6 | 4.191 s → 3.210 s (7) | 5.425 s → 4.611 s (5) |
| single | 58 | 56 → 57 | 55 → 57 | 2.203 s → 1.860 s (56) | 3.763 s → 3.220 s (55) |
| toolbar | 12 | 11 → 12 | 9 → 12 | 1.778 s → 2.007 s (11) | 4.044 s → 3.954 s (9) |

## Failure review

- **Saved build** missed commands 20, 28, 40, 50, 60, 84 and 86. These included a conflicting digit and element ID, an attempt to open an app window, a lost formatting state, a wrong app, a spoken label error and two wrong rows.
- **First combined pass** missed 40 and 68. On 68 the model asked for clarification about Minimal without calling the tool. The follow-up clicked it correctly. Replies on 17, 82, 86, 91, 92 and 98 failed the separate acknowledgment check.
- **Follow-up, 40** activated Italic and then Strikethrough. Italic switched off. Jarvis reported partial completion. Direct Accessibility presses reproduced this behavior without a model in the disposable TextEdit document, with both 150 ms and 1.5 s additional pauses. Each setup press already included a 220 ms delay.
- **Follow-up, 60** transcribed Rows as “rose.” The first lookup failed and the next call pressed Options. The first combined pass had the correct transcript and recovered the requested Rows label. A subsequent guard now asks for clarification after a failed simple named lookup and blocks substitute actions until fresh user input. The [separate replay](accuracy-guard-replay.json) supplied both recorded model calls and the recorded transcript to the patched controller on the live Safari page, with fresh decision and vision requests and driver input disarmed. Neither call reached the driver. The page was unchanged. This is a refusal check. It did not recover the intended label or replace the scored trial. The subsequent guard has no new full-suite live score.
- **Follow-up, 95** opened the Group menu in Finder. It was first observed open at 1.277 s and was closed by the end readings. This remains a failure.
- **Follow-up, 92 and 93** passed the action check but the reply inferred a filtered board on one and omitted the first requested toggle on the other.

### Chrome state anomaly

The dedicated Chrome window closed after follow-up command 73. Preflight rejected the missing window before submitting 74. The same local page was reopened at the same size. Commands 82–85 logged the exact requested presses, but the top Review control was also on at the end despite being off in the recorded starting state. Setup sometimes struggled to clear it. The logs cannot establish whether a delayed reset, stale accessibility state or some other activity caused it. After 85 I stopped between submissions and opened a fresh isolated profile with the same page. None of those four records were replaced. The stricter metric disqualifies all four, including command 82 where both Review controls were on. The requested controls were activated in all six spatial trials, but only two of the six ended without an extra control active. Neither prior run showed this issue.

## Isolating the changes

The six Chrome requests with duplicate labels were also submitted using capture changes alone and the earlier position logic alone. The two additional sets used the same model providers, recordings, guard and fixture. These are small diagnostic runs with fresh model sampling. They cannot isolate the effect of each change on the full 100.

| Build | Actions / 6 | Actions + replies / 6 | First capture median | Reply median | Missed commands |
|---|---:|---:|---:|---:|---:|
| Saved | 4 | 4 | 0.261 s | 3.944 s | 84, 86 |
| Capture only | 5 | 4 | 0.257 s | 3.720 s | 86 |
| Position only | 6 | 5 | 0.252 s | 3.761 s | None |
| Final | 6 | 6 | 0.235 s | 3.571 s | None |

In the main live run, the saved build used the system fallback in 232/232 capture attempts. The final build used it in 0/222 attempts.

For the [capture-only timing test](accuracy-captures.csv) I took 100 new window snapshots per build with a long edge of 1,280 pixels. Each app had the same weight as in the main test. I split its samples in half, alternating blocks in saved, updated, updated, saved order. Each block used a fresh Python process. I checked window identity and decoded JPEG dimensions, then discarded the pixels. No model calls or clicks were involved in this timing test.

| Window capture | Samples per build | Saved | Updated |
|---|---:|---:|---:|
| Overall median | 100 | 174.7 ms | 59.7 ms |
| Overall p95 | 100 | 231.8 ms | 281.4 ms |
| First capture in each process, median | 12 | 229.9 ms | 281.2 ms |
| Subsequent captures, median | 88 | 173.2 ms | 59.4 ms |

The updated median fell 65.8%, driven by repeated captures. A first capture cost about 51 ms more at the median. All reference samples fell back to system tools and all updated samples used ScreenCaptureKit, so this experiment cannot measure the new ImageIO fallback in isolation. Finder and Chrome had a one-pixel difference in the short edge from rounding. The controller converts points using the actual frame dimensions. The live timings above include additional fixture checks.

## What changed

- Jarvis checks the app, label, position and step order in simple requests against the current accessibility tree. It recognizes role prefixes like “button 3” and refuses conflicting control numbers. The usual approval and action risk checks still apply.
- After a transient miss, Jarvis retries a window lookup or an empty hit test once. It checks the control again after the risk decision. It can suppress another press even when the last scoped click was submitted and its result is uncertain.
- Jarvis checks two readings for a stable change in the same window. Supported evidence includes checkbox and radio state, a menu child, Calculator digits and the width of a PDF page in Preview. For multi-step toggle requests it can recheck earlier changes before reporting completion.
- Background capture reuses a short-lived filter tied to one window. It asks for fresh pixels every time. When the window is unavailable through ScreenCaptureKit, Jarvis can resize the private screenshot in process using ImageIO. The system resizer remains available if ImageIO fails.

## How the test ran

The three complete runs and two six-command checks totaled 312 live commands and 335 recorded control activations, excluding setup. The recorded realtime model charges were about $1.47, excluding separate decision and vision calls. No submitted command was replaced.

The reference was a saved copy of the code that originally scored [92/100](bench-100-commands.md). The [previous comparison](bench-capture-position.md) scored 77/100 and 66/100 under different conditions. The test ran the saved reference first, followed by the two isolated changes and the first combined build. A further 100-command run tested the revised voice instructions and verification messages. All runs used the same Mac. A process lock limited the live harness to one command at a time. The Mac was shared with other work, including a build during the reference run. App order and changing load can affect latency. These measurements describe this run and cannot establish how much of the time difference the code alone caused.

Each full run used the original 50 text prompts and 50 recorded synthetic utterances. All used a new connected Jarvis session per command, the click tool, preapproved background access to one fixture and the real configured providers. OpenAI `gpt-realtime-2.1-mini` selected tool calls and generated speech, OpenAI `gpt-6-luna` made decisions, and Anthropic `claude-haiku-5-5` provided visual pointing when needed. The in-memory client replayed microphone frames in real time and consumed playback events. No model was given an answer key.

The driver used macOS Accessibility presses on live apps. It blocked foreground mouse injection, unrelated windows, non-test controls, extra activations and repeated controls within a command. A wrong permitted control could still be pressed. For a missing hit on another desktop, the fixture adapter accepted only one enabled control containing the same point. Safari and Finder images were restricted to the local page and the two toolbar controls respectively. Chrome used an isolated profile. Both browsers used local test pages. TextEdit and Preview used disposable documents, and Finder used a test folder. These results apply to guarded background clicks. They do not measure arbitrary apps, unrestricted retries or physical mouse movement.

Each trial started from a checked fixture state. The reference and candidate had to match exactly, including the text formatting, PDF width, closed menus and cleared browser toggles. Calculator started at zero except that the zero, Clear and Delete trials started at five. A setup failure could be retried before submission. A submitted command could not be replaced. Trials had a 22-second observation loop and a final state check. The required controls had to be activated in order, the requested effects had to coexist, and two end readings 150 ms apart had to agree. Duplicate controls numbered 1 and 2 are the upper and lower copies. An attempted repeat is logged even when the guard blocks it.

The reply score additionally requires a finished acknowledgment of the correct outcome. I checked the spoken transcripts against the app state, including denials after a successful press and claims of effects beyond the local toggle. Clean trials also had one successful tool call per required step. Failed actions always score zero on both reply measures. Each run has only one observation per command. Even 100/100 on this set would not establish 99% reliability on new requests.

Timing starts at text submission or the end of the recorded utterance. It excludes connection setup, fixture preparation, the user's speaking time and physical audio playback. The state change time is the first independent observation of the goal after the required presses, counted only when the final state was correct. Reply completion uses the provider's response-done event. Capture timing in the live test includes scope validation and any cropping. Medians and nearest-rank p95 values use the same eligible IDs on both sides for each row. A lower median can coexist with a slower tail or more failures.

## Audit the results

The [first combined run](accuracy-first-pass.csv) and [final paired trials](accuracy-trials.csv) include model requests, actual activations, before and after state, replies, capture attempts and per-command timings. The [isolated live trials](accuracy-ablation.csv) are separate from the main denominator. The [fixture rules](../scripts/click_trial.py) validate resets and recompute action scores from those records.

```sh
python3 scripts/report_click_benchmark.py docs/accuracy-first-pass.csv --strict
python3 scripts/report_click_benchmark.py docs/accuracy-trials.csv --strict
python3 scripts/report_click_benchmark.py docs/accuracy-trials.csv --strict --input speech
python3 scripts/report_click_benchmark.py docs/accuracy-trials.csv --strict --kind ambiguous
```
