# Finder and TextEdit live comparison

**All 900 submissions are complete.** Each build ran the same 150 commands three times on six real Mac apps. The candidate passed **419/450 strict trials (93.11%)**, one more than the baseline. Exceeding 98% required 442 passes. The candidate fell 23 short.

The clearest change was in Finder, which gained five strict passes. The two ordered TextEdit sequences still failed all six attempts on both builds. Overall median action time was identical, and correct replies finished 50 ms sooner at the median. The slowest trials got worse. The candidate’s 95th percentile rose by 1.36 seconds for correct actions and 1.59 seconds for correct replies. The confidence intervals below leave both the accuracy difference and the median speed differences uncertain.


| Outcome | Baseline | Candidate | Difference |
|---|---:|---:|---:|
| Strict action | 418/450 (92.89%) | 419/450 (93.11%) | +0.22 pp |
| Correct end state | 424/450 (94.22%) | 426/450 (94.67%) | +0.44 pp |
| Strict action and accurate reply | 395/450 (87.78%) | 409/450 (90.89%) | +3.11 pp |
| Commands passing all three times | 125/150 (83.33%) | 123/150 (82.00%) | -1.33 pp |

On the same command and pass, both builds passed 399 times and both failed 12 times. The candidate passed 20 trials the baseline missed and missed 19 the baseline passed.

## Strict accuracy by pass, app and input

| Group | Baseline | Candidate | Difference |
|---|---:|---:|---:|
| Pass 1 | 140/150 (93.33%) | 146/150 (97.33%) | +4.00 pp |
| Pass 2 | 135/150 (90.00%) | 135/150 (90.00%) | +0.00 pp |
| Pass 3 | 143/150 (95.33%) | 138/150 (92.00%) | -3.33 pp |
| Calculator | 81/84 (96.43%) | 77/84 (91.67%) | -4.76 pp |
| Finder | 21/30 (70.00%) | 26/30 (86.67%) | +16.67 pp |
| Google Chrome | 104/108 (96.30%) | 103/108 (95.37%) | -0.93 pp |
| Preview | 58/60 (96.67%) | 59/60 (98.33%) | +1.67 pp |
| Safari | 79/84 (94.05%) | 79/84 (94.05%) | +0.00 pp |
| TextEdit | 75/84 (89.29%) | 75/84 (89.29%) | +0.00 pp |
| First 100 IDs | 282/300 (94.00%) | 283/300 (94.33%) | +0.33 pp |
| Next 50 IDs | 136/150 (90.67%) | 136/150 (90.67%) | +0.00 pp |
| Text | 211/225 (93.78%) | 209/225 (92.89%) | -0.89 pp |
| Speech | 207/225 (92.00%) | 210/225 (93.33%) | +1.33 pp |

## Matched latency

All times are in milliseconds. A negative change means the candidate was faster.

| Measure | Pairs | Baseline median | Candidate median | Change | Baseline p95 | Candidate p95 | Faster pairs |
|---|---:|---:|---:|---:|---:|---:|---:|
| First capture | 434 | 646.5 | 661.0 | +2.24% | 1,859 | 1,700 | 198 |
| First tool call | 449 | 1,009 | 1,011 | +0.20% | 1,681 | 1,706 | 226 |
| Correct action | 398 | 3,166.5 | 3,166.5 | +0.00% | 8,085 | 9,448 | 206 |
| First tool result | 440 | 3,565.5 | 3,835.5 | +7.57% | 9,827 | 10,617 | 220 |
| Complete correct reply | 368 | 4,848.0 | 4,798.0 | -1.03% | 10,730 | 12,316 | 187 |
| Speech start to complete correct reply | 184 | 7,653.0 | 7,414.5 | -3.12% | 13,536 | 14,982 | 94 |

A paired bootstrap with 2,000 draws resampled command IDs, retaining all three repetitions. Approximate 95% intervals were -2.67 to +2.89 percentage points for strict action, -0.67 to +6.89 points for strict plus reply, -5.84 to +5.10% for median time to correct action and -6.72 to +6.57% for median time to correct reply. These intervals do not adjust for system load or user activity.

## Where the changes helped

**Finder.** The requested menu was observed open at least once in all 30 trials on each build. Nine baseline menus closed before the final readings, compared with four on the candidate. Strict passes rose from 21/30 to 26/30. Strict actions with accurate replies rose from 13/30 to 26/30. Across 20 matched successes, the median action took 567 ms longer. The small sample and desktop activity limit what these numbers establish.

**TextEdit.** Both builds passed 75/84 strictly and reached 79/84 correct final states. Commands 40 and 115 explicitly ask for italic first and then strikethrough or underline. Each build failed all six of these strict trials. Four recovered with a third press. In pass 2 one sequence finished without both effects and the other stopped after italic. The change for unordered formatting cannot resolve those explicit sequences.

**Other apps.** The candidate gained one strict pass in Preview, lost four in Calculator and one in Chrome, and tied in Safari. These shifts offset most of the Finder gain. The run does not establish that the code changes caused the differences in these other apps.

Across all apps the candidate recorded 16 trials without a logged press, three partial sequences, three interruptions, four extra formatting repairs and five failures of the final state after the expected sequence. No recorded press substituted a different control for the requested one. The largest remaining opportunity is to avoid stopping before a required action, while still refusing to press in an unverified window.


## The final 674 submissions

All 226 earlier rows match the saved checkpoint field for field. Four pass 1 pairs straddled the pause, for commands 2, 22, 118 and 149. This left 338 baseline and 336 candidate submissions. The full comparison uses all 450 matched pairs.

| Resumed portion only | Baseline | Candidate |
|---|---:|---:|
| Strict action | 312/338 (92.31%) | 308/336 (91.67%) |
| Correct end state | 316/338 (93.49%) | 313/336 (93.15%) |
| Strict plus reply | 293/338 (86.69%) | 301/336 (89.58%) |
| Logged driver presses | 364 | 356 |

The following medians run from baseline to candidate. The second column counts successful action pairs with both timestamps. Each other metric uses its own matched measurements. The two session rows include only pairs completed entirely in that session. The resumed portion contains 335 complete pairs.


| Group | Strict pairs | First capture (ms) | Correct action (ms) | Correct reply (ms) |
|---|---:|---:|---:|---:|
| Calculator | 74 | 593 → 580 | 3,385.5 → 3,574.5 | 5,391.0 → 5,972.0 |
| Finder | 20 | 656.0 → 630.0 | 2,966.5 → 3,533.0 | 4,981.5 → 5,138.5 |
| Google Chrome | 99 | 905.5 → 861.0 | 3,176 → 3,096 | 4,819.5 → 4,759.0 |
| Preview | 57 | 1,032 → 1,012 | 3,343 → 3,336 | 4,979 → 4,983 |
| Safari | 76 | 309.5 → 334.5 | 2,668.0 → 2,665.0 | 3,813.5 → 4,057.5 |
| TextEdit | 72 | 482.0 → 453.0 | 3,302.5 → 3,194.0 | 5,185 → 4,810 |
| First 226 submissions | 104 | 361.0 → 377.0 | 2,534.0 → 2,547.5 | 3,761 → 3,888 |
| Resumed 674 submissions | 290 | 727.5 → 732.0 | 3,478.5 → 3,454.0 | 5,252 → 5,211 |

## What changed

**Finder.** The controller now waits briefly for a pause in physical mouse, keyboard and scroll activity before opening a background toolbar menu. The delay is capped at 1.5 seconds and included in action latency. It rechecks the original window and closed state before pressing. Finder’s Group button reports `kAXErrorNoValue` for its children when closed. The reader distinguishes that from a failed read. When a popup covers the button with a menu item, the reader checks the corresponding control in the main window’s toolbar for an open menu. This fallback can supply evidence only. It cannot dispatch a click.

**TextEdit.** At an empty insertion point, pressing underline or strikethrough after italic cleared italic in the disposable rich text document. Giving the text area focus or reselecting the main window did not prevent it. Applying the decoration first preserved both settings in a separate probe. Jarvis plans that order for unordered pairs such as “In TextEdit, toggle italic and underline.” For explicit sequences it keeps the original order. If a setting appears lost, it gives TextEdit 60 ms to finish updating and checks for a spontaneous recovery before the existing guarded repair. Both builds must verify the same selection and window and can restore one lost setting only when the original request allows it.

The suite includes explicit ordered sequences. It does not measure the unordered planning branch. Starting states, click order and scoring remain unchanged. The runner never changes the text selection to manufacture a pass.

## Trial design

I froze the Python packages immediately before and after the changes. Their SHA-256 prefixes are `ad2ea1e858ab5020` and `349cd413c323e0f7`, computed over each sorted package-relative Python path, a null byte, its contents and another null byte. The baseline is the candidate from the [previous comparison](bench-reliability.md). Both builds were measured again.

Each pass used the [same 150 commands](strict-click-trials.csv), with 75 text requests and 75 byte-identical synthetic WAV recordings. The original CSV cohort named `unseen` has appeared in earlier runs. The runner fed microphone frames and collected the actual realtime output. Jarvis used OpenAI `gpt-realtime-2.1-mini` and `gpt-6-luna` with `claude-haiku-5-5` configured as the separate pointing fallback. A fresh connected session received one request, permission for one app window and the click tool. The models did not receive expected outputs.

Each app and browser page used a queue with IDs shuffled using seed 4159 plus the pass number. Baseline and candidate ran in adjacent pairs with alternating order. Apps could overlap during model calls and state reads. A lock serialized driver presses. The runner reserved each submission once and could retry setup only before submission. It checked each starting state against the original manifest. Real macOS Accessibility presses were limited to approved controls in Calculator, a test folder, disposable documents and local browser pages. Finder and Safari images were cropped to the tested regions. The harness disabled raw mouse injection. These results describe scoped background control, not arbitrary pixel-only interaction.

**Scoring.** Strict success requires the exact press sequence, the requested effects present together, no additional monitored activation, two matching end readings 150 ms apart and no interruption. A third formatting press remains a strict failure. Correct end state is reported independently. Strict plus reply also requires a complete accurate acknowledgment. Nonstandard transcripts were checked for denials, incorrect labels or positions, missing steps and claims beyond the observed effect. This last assessment involves judgment. The CSV preserves the transcripts.

**Timing.** Matched latency uses pairs with measurements on both sides and, for correct actions and replies, success on both sides. Time starts at text submission or the end of speech. Correct action ends at the first observed requested effect on a strict success. Correct reply ends when the realtime provider finishes the acknowledgment. The speech-start measure adds the replay including 200 ms of leading silence. Session connection, setup and physical playback are excluded. The p95 uses nearest rank.

**Conditions.** The Mac was in active use. As in the previous comparison, both queues for each paired request used the same load and foreground checks before submission. Finder waited for a quiet interval before each attempt, up to 23 seconds. This setup wait is outside measured latency. Physical input can dismiss a menu. Foreground switches can interrupt operations, and high load can delay screen and Accessibility reads. Results include these effects.

## Interpreting the comparison

The Mac was under sustained CPU and memory pressure during part of the run. The one-minute load average sometimes exceeded 100 on 18 logical cores. The original queues waited for load to fall below app-specific thresholds of 25 to 31. After 300 submissions, I allowed a queue to proceed under higher load if its window, control state and a separate setup capture were responsive. I staggered the extra checks and later allowed 2.4 seconds for the combined check, up from 1.6. During the worst spikes I paused new work above a load of 100. These changes applied equally to both builds. Setup time is excluded. Foreground changes, timeouts and slow captures during a submitted command count in the results.

Safari exited several times. I reopened only the local test page, checked the approved window and page URL and adjusted the crop to track the same region of the page when browser chrome or display geometry changed. While Safari was visible, the hit test sometimes returned the text label where the checkbox was expected. I retained those failures and restored the hidden test window. A later desktop lock interrupted Calculator 10 in candidate pass 3. The workspace changed during testing, but the two frozen packages retained their original hashes. All submitted failures stayed in the CSV.

Chrome ran in temporary isolated profiles. Independent page logs were available for 209 of 216 trials. The trusted click sequences agreed with the driver and active controls agreed with the final Accessibility states in every available observation. Seven missing page logs do not remove those trials from the Accessibility scoring.

### Load and timing

As a descriptive check, I split pairs at the highest original load threshold, 31. In the 258 pairs where both submissions started at or below it, each build passed 245 strict trials. The baseline and candidate medians to a correct action were 2.469 s and 2.494 s. In the 192 pairs with at least one submission above 31, the scores were 173 and 174, with medians of 4.397 s and 4.137 s. This split was chosen after collection and does not control for the mix of apps and commands. All trials remain in the headline scores.

## Offline audit

The [900 trial records](menu-format-trials.csv) include prompts, transcripts, observed actions, tool responses, timings and states. Baseline and candidate logged 491 and 486 driver presses respectively, and 658 and 647 decision calls. The separate vision fallback logged use in one candidate trial. One strict baseline success, Safari command 67 in pass 2, has no timestamp for the first correct state. The matched action latency therefore uses 398 of the 399 pairs where both builds passed.

Run the following from the repository root to check the manifest and recorded outcomes, print matched timings and reproduce the intervals without sending commands to apps or models.

```sh
python3 scripts/report_repeated_clicks.py docs/menu-format-trials.csv --intervals
```
