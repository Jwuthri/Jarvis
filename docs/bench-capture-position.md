# Screen capture and positional disambiguation

December 27, 2026 UTC · [Scored trials](capture-position-trials.csv)

**The update sped up capture and improved row selection, but overall reliability fell.** The first capture took 27% less time at the median. On repeated labels, the updated build chose the requested control in five of six trials, up from four. Across all commands it achieved the requested app state 66 times, down from 77. I would keep this build experimental.

The updated build recovered seven commands the baseline missed and lost 18 the baseline completed. Removing all three interrupted pairs leaves 76/97 correct changes on the baseline and 66/97 on the update. There were 97 recorded activations on the baseline and 85 on the update. One command could involve two activations.

The median for completed replies fell 13.4% when errors were included. Only 73 pairs had a completed reply from both builds. Among the 38 pairs where **both the action and the acknowledgment were correct**, the updated build took 120 ms longer at the median. On the 59 shared app successes, the updated build was quicker on 29. The median within-prompt difference was 44 ms slower even though the difference between the two group medians favored the update.

## Results

| Outcome out of 100 commands | Baseline | Updated |
|---|---:|---:|
| Correct app state and activation order | 77 | 66 |
| Correct app change and accurate final reply | 57 | 54 |
| Correct reply with one successful call per step | 52 | 49 |
| No recorded activation | 11 | 20 |
| At least one wrong control | 6 | 3 |
| Incomplete sequence with a correct prefix | 0 | 1 |
| Expected controls pressed, final state missing or incorrect | 6 | 10 |
| Correct app change without an accurate acknowledgment | 20 | 12 |

| Time from submission or end of speech | Matched pairs | Baseline median | Updated median | Median reduction | P95 before | P95 after | Faster pairs |
|---|---:|---:|---:|---:|---:|---:|---:|
| First tool call | 96 | 1.202 s | 1.180 s | 1.8% | 1.882 s | 2.077 s | 46 |
| Verified app change | 59 | 5.349 s | 4.900 s | 8.4% | 20.617 s | 16.508 s | 29 |
| First result to the model | 93 | 6.268 s | 5.235 s | 16.5% | 20.058 s | 15.088 s | 53 |
| First audio after a tool result | 87 | 8.237 s | 7.422 s | 9.9% | 20.567 s | 15.707 s | 49 |
| Reply generated, including errors | 73 | 9.000 s | 7.792 s | 13.4% | 18.276 s | 19.178 s | 43 |
| Reply generated, both correct | 38 | 7.280 s | 7.401 s | -1.6% | 18.276 s | 19.838 s | 18 |

## Capture time

The first capture is measured from the start of the capture call within each trial. These rows compare only commands with a completed capture on both builds.

| Measure | Baseline | Updated |
|---|---:|---:|
| Commands | 93 | 93 |
| First capture median | 2.071 s | 1.509 s |
| Commands with a capture taking at least two seconds | 67 | 42 |
| System tool fallback attempts | 228/235 | 234/243 |

Both builds used the slower system capture tools on more than 96% of attempts in this subset. The shorter timeout reduced the wait before fallback. The live experiment offers little evidence about the benefit of reusing a native filter. A separate local check on Calculator and TextEdit took 55–62 ms per repeat frame before the concurrent load. That check excluded model, control and reply time.

The baseline produced 86 complete replies and the updated build produced 82. Among the 97 uninterrupted pairs, the test adapter used a background accessibility-tree lookup on 56 baseline and 48 updated commands. These are command counts, including lookups during verification.

## Duplicate labels

The first instance is the top control. The second instance is the bottom control. A dash indicates no recorded activation.

| Command | Requested | Baseline activated | Updated activated |
|---|---|---|---|
| 81 | Review:1 | Review:1 | Review:1 |
| 82 | Review:2 | Review:2 | – |
| 83 | Details:1 | Details:1 | Details:1 |
| 84 | Details:2 | Details:1 | Details:2 |
| 85 | Inspect:1 | Inspect:1 | Inspect:1 |
| 86 | Inspect:2 | Inspect:1 | Inspect:2 |

For command 86 the updated model only supplied “Inspect button.” Jarvis used “bottom” from the speech transcript to press the second control. For command 84 the baseline pressed the top Details button. The updated build pressed the bottom one but reported failure. The six prompts cover three labels in one layout, so the observed improvement is preliminary.

Two [diagnostic retries](capture-position-diagnostics.csv) ran after the corresponding primary tests. Command 82 pressed the bottom Review button, but its state was off at the end. Command 50 pressed Zoom In when the prompt requested Zoom Out. Neither retry changed the primary results.

## Results by app, input and command type

Each section partitions the same 100 prompts. Arrows show baseline and updated results respectively.

| Group | Commands | Correct app change | Correct change and reply | Median change | Median reply |
|---|---:|---:|---:|---:|---:|
| Calculator | 20 | 18 → 15 | 13 → 10 | 4.662 s → 5.031 s | 6.936 s → 7.704 s |
| Finder | 6 | 2 → 2 | 0 → 2 | 3.660 s → 4.838 s | 11.403 s → 10.000 s |
| Google Chrome | 22 | 18 → 17 | 14 → 16 | 5.495 s → 3.847 s | 8.482 s → 6.015 s |
| Preview | 14 | 10 → 8 | 6 → 4 | 5.654 s → 7.991 s | 9.018 s → 7.949 s |
| Safari | 18 | 11 → 9 | 10 → 8 | 6.389 s → 5.976 s | 10.646 s → 12.680 s |
| TextEdit | 20 | 18 → 15 | 14 → 14 | 5.335 s → 4.710 s | 7.747 s → 6.552 s |
| Speech | 50 | 34 → 28 | 26 → 19 | 6.221 s → 7.016 s | 9.758 s → 8.099 s |
| Text | 50 | 43 → 38 | 31 → 35 | 4.968 s → 4.535 s | 8.389 s → 6.950 s |
| Duplicate labels | 6 | 4 → 5 | 3 → 4 | 5.495 s → 3.808 s | 9.495 s → 5.973 s |
| Finder menus | 6 | 2 → 2 | 0 → 2 | 3.660 s → 4.838 s | 11.403 s → 10.000 s |
| Icons | 9 | 9 → 8 | 5 → 6 | 4.130 s → 3.232 s | 5.390 s → 5.513 s |
| Two-step commands | 9 | 7 → 4 | 7 → 4 | 5.743 s → 9.357 s | 9.082 s → 12.093 s |
| Simple labels | 58 | 47 → 41 | 37 → 34 | 5.383 s → 5.031 s | 9.090 s → 7.547 s |
| Preview toolbar | 12 | 8 → 6 | 5 → 4 | 5.610 s → 7.991 s | 9.018 s → 7.949 s |

## What changed

The baseline is the working tree immediately after the [previous 100-command run](bench-100-commands.md). Both builds ran again on the same Mac. Comparing the new results to the previous run directly would mix different display geometry, window visibility, and system load.

- ScreenCaptureKit now checks whether the requested window is on screen before enumerating sources. It can locate a background window on a different desktop by its exact window ID. The background driver reuses a single-window content filter for at most five seconds while the window ID and bounds stay unchanged. Every screenshot still requests fresh pixels. Ending the job, a permission failure or a capture error clears the filter. The callback timeout dropped from 2 seconds to 400 ms. A timeout falls back to the same window using system capture tools.
- A simple, low-risk request for a particular copy of a repeated label can now use the position from the original request even when the tool call leaves it out. Jarvis checks the transcript against the current list of controls. It can wait for late speech text when duplicate labels are plausible. Tied positions, incompatible numbers and changed targets are refused. The risk check still runs. Complex requests continue through the existing resolver.

## Experimental conditions

The prompts, expected controls and 50 synthesized speech files were reused from the previous run. Each build received 50 text commands and 50 recordings. The first build alternated between pairs within each input mode. Independent apps ran concurrently, with a lock for each app. Each prompt used a fresh, connected Jarvis conversation, a preapproved background test window and the click tool alone. The live providers were OpenAI `gpt-realtime-2.1-mini` for speech and tool selection, OpenAI `gpt-6-luna` for decisions and Anthropic `claude-haiku-5-5` for vision pointing when needed.

The driver pressed real macOS controls through Accessibility. Test guards restricted actions to one permitted left-click activation per step, rejected repeated controls within a command and blocked foreground mouse events. They allowed wrong controls within the test set. When system point lookup missed the background window on another desktop, a test adapter required exactly one enabled permitted control at the same point. These measurements apply to guarded background control. They do not measure the unguarded duplicate rate or foreground mouse movement.

Calculator used the display. TextEdit used formatting controls on a disposable RTF. Preview used a test PDF, measuring page width for zoom. Safari and Chrome used local test pages with actual checkboxes and toggle buttons. Chrome labels ending in `:1` and `:2` mean the top and bottom controls respectively. Safari images were restricted to the page and Finder images to a small toolbar region of a temporary folder. Each control was reset before submission. Other settings and unrelated switches could vary. After seeing delayed Chrome changes, the harness waited for three consecutive reset checks before later Chrome submissions on both builds.

### Interruptions and scoring

The Mac was under heavy load during the run. Concurrent trials, other running workloads, desktop switches and slow accessibility responses affected both builds. Several windows became unavailable. Only setup failures before submission were retried in the primary experiment. Interrupted submissions count as failures. Blank fields are missing measurements. They are never treated as zero latency.

- Finder crashed after the new build pressed Group on command 95. The audit recorded the press, and macOS recorded an AppKit window layout exception. The cause is uncertain. The remaining Finder runs used the reopened test folder in a hidden window. The result for 95 has no final state, transcript or timing.
- The test windows closed during new-build commands 50 and 82. The audit shows no successful activation in either. The remaining prompts used reopened fixtures. Separate diagnostic retries do not replace those failures.

The timer begins at text submission or the end of the recorded speech. Connection setup, preflight resets, user speaking time, microphone input and playback are excluded. An app success requires pressing the exact controls in order and observing the correct final state. The change time is the first observation of that state after all required presses, kept only for successes. The final reply must acknowledge the correct outcome. I checked the transcripts separately because an app can change even when Jarvis reports failure. Claims that a local test button actually bookmarked or reloaded a page were scored as incorrect. A malformed extra argument from command 53 is omitted in the CSV. A clean success also requires one successful tool call per requested step. The harness stopped waiting after about 22 seconds. Reply times exclude missing final replies and preliminary narration. Failed replies can be fast, so the table also gives completion time for pairs successful through acknowledgment.

Timing comparisons use the intersection of prompts with that observation on both builds. P95 uses nearest rank. Capture time includes native attempts, fallback work and the test driver's window checks and cropping. Capture attempts and fallback invocations are counted separately because failed calls may never produce a frame. Repeated measurements within a command are separated by vertical bars in the CSV.

Recalculate the paired metrics without opening apps or contacting models.

```sh
python3 scripts/report_click_benchmark.py docs/capture-position-trials.csv
python3 scripts/report_click_benchmark.py docs/capture-position-trials.csv --kind ambiguous
python3 scripts/report_click_benchmark.py docs/capture-position-trials.csv --input speech
```
