# Verified click benchmark on macOS

December 26, 2026 UTC · Calculator and TextEdit · [All 48 trials](verified-click-trials.csv)

## Before and after

Median reply generation finished **53% sooner** on the final build. On the six prompts both builds completed in the app, the median time to the requested change fell **26%**. The baseline's four blocked retries contributed to longer replies. These numbers describe this small run in background mode. They do not predict performance in other apps or foreground pointer mode.

| Metric | Baseline | Final |
|---|---:|---:|
| First tool call activated the intended control | 6/8 | 8/8 |
| Correct app change, including recoveries | 6/8 | 8/8 |
| One request and correct acknowledgment | 2/8 | 8/8 |
| Extra click request after activation | 4/8 | 0/8 |
| Vision pointer used | 4/8 | 0/8 |
| Decision model calls | 29 | 16 |
| Median time to app change on 6 common successes | 2.62 s | 1.94 s |
| Median time to finish generating a reply, all eight commands | 6.59 s | 3.09 s |

## Final build by command

| App | Input | Control | Click requests | App changed | Reply finished |
|---|---|---|---:|---:|---:|
| Calculator | text | 7 | 1 | 2.702 s | 4.000 s |
| Calculator | speech | 4 | 1 | 2.280 s | 3.493 s |
| Calculator | text | 2 | 1 | 1.610 s | 2.590 s |
| Calculator | speech | 8 | 1 | 1.913 s | 2.835 s |
| TextEdit | text | bold | 1 | 1.976 s | 3.461 s |
| TextEdit | speech | italic | 1 | 1.688 s | 3.118 s |
| TextEdit | text | underline | 1 | 1.466 s | 2.933 s |
| TextEdit | speech | strikethrough | 1 | 2.092 s | 3.064 s |

On the final build the median observed change took 1.94 s across successful commands, 1.79 s from text submission and 2.00 s from the end of speech. Only successful trials have a change time.

## What changed during testing

We kept each run in the CSV, including the regressions. Only the baseline and first update were interleaved. The later builds repeated the same eight prompts in a fixed order.

| Build | Correct app change | One request and correct reply | Commands with a follow-up click request after activation | Vision used | Median reply completion |
|---|---:|---:|---:|---:|---:|
| Before this change | 6/8 | 2/8 | 4/8 | 4/8 | 6.59 s |
| Initial verification and matching | 8/8 | 7/8 | 1/8 | 1/8 | 2.73 s |
| Compound labels and pointer verification | 5/8 | 4/8 | 1/8 | 3/8 | 4.19 s |
| App name and control scope | 8/8 | 7/8 | 0/8 | 0/8 | 3.27 s |
| Final, including the numeric label guard | 8/8 | 8/8 | 0/8 | 0/8 | 3.09 s |

* In the baseline, the model asked for the Calculator app instead of 4 and asked for another confirmation on Italic without acting. It retried four successful clicks. The harness blocked the extra activations. The model then reported failures.
* The first update verified changes for seven commands. “Strike-through” missed the “strikethrough” accessibility label. The vision pointer located the switch and Jarvis tried to click it again by element number.
* A separate continuous pilot on that first update kept one conversation per app. All eight requests changed the intended state without repeats, but two replies incorrectly described a switch as already on. The pilot used two Calculator commands followed by six TextEdit commands. Its results are separate from the fresh-session comparison.
* In the next run the spelling and vision fixes worked. Four commands targeted the app itself. On 7 the model recovered after a blocked attempt but reported failure. On 4 and Bold no permitted control was activated. On 8 the model supplied “Calculator app” together with element 1, which pressed Delete on the empty display. That run had seven completed replies.
* The next version tells the model to supply the app and control in a single call and rejects a bare app name as the target in a bound background window. The model still chooses what to click. The code also checks for a conflicting element number when the label identifies a different control.
* On that run all eight controls changed. For 8, the model guessed element 8 before seeing a list. The harness blocked the wrong control. A retry clicked the digit but the model reported failure. The final build checks for a collision between an unseen number and a printed label and requests clarification from the model before posting input.

## What Jarvis verifies

For an accessibility toggle, the value must switch between on and off in the same window. For a digit in macOS Calculator's standard input, the new integer must match the previous display with that digit appended, accounting for the starting zero. An unrecognized value, unrelated change or unavailable control cannot establish success. On a vision-guided click the point must also hit a unique matching accessibility control. The check never moves the chosen click point.

For a single-click instruction, Jarvis keeps the most recent verified control and checks its value again before acknowledging a duplicate without sending more input. The check is scoped to the request, process, window and element. A new user request or intervening action allows a new click. Automated tests exercise the duplicate path directly, including concurrent requests by label and element number.

## How to interpret the results

* The baseline is a snapshot of the working tree just before this change, including the earlier capture, matching and image-delivery improvements. The same Python environment ran both builds. Both used `gpt-realtime-2.1-mini` for speech and tool calls, `gpt-6-luna` for decisions and `claude-haiku-5-5` for visual pointing when needed.
* The temporary harness ran on macOS with real Calculator and TextEdit windows. It allowed only the click tool in a session with the usual risk checks. When the model omitted the app, the harness bound the session to the test app. It checked the process, window, document and allowed controls and never supplied target coordinates. Only one physical activation was allowed per command. Rejected repeats can affect the model's final explanation and its duration.
* Foreground focus was unstable. A preliminary background mouse event did not update Calculator. The paired tests therefore used the standard background driver, which activates real controls through macOS Accessibility. The [earlier foreground benchmark](bench-real-clicks.md) used the global pointer. Compare the two builds within this run. Setup probes and two initial calls refused for missing app names before binding the test window are excluded.
* Each build received the same prompts, “In [app], click the [control] button once.” Each matched trial began in a fresh connected session after a warm capture, with Calculator showing zero or the requested formatting toggle off in a temporary document. Other formatting could differ between runs. Four prompts used text and four used the same synthesized recordings across builds, streamed through Jarvis at 24 kHz in real time.
* The clock starts at text submission or the end of speech. An independent observer checked the actual control under the requested point and polled the display or toolbar for the intended change. A correct click requires both. A clean completion also requires one click request and a correct acknowledgment. All reply times include errors and retries. They exclude connection setup, microphone hardware, client transport and speaker playback.
* In the [CSV](verified-click-trials.csv), times are in milliseconds. A driver attempt includes a request stopped by the one-activation guard. App verification records evidence returned by Jarvis itself, separately from the independent hit check. Blank timings are missing events. The sample is small, with one matched run per prompt. Model choices and network delays can vary.
