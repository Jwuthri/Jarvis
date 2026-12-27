# Jarvis window and click reliability

**All 900 trials are complete.** The candidate passed **432 of 450 strict actions (96.00%)**, three more than the baseline. Exceeding 98% required 442 passes. The candidate finished ten short. TextEdit formatting and Finder menus account for 11 of the 18 misses.

The clearest gain was speed. Among matched successes, median time to the correct action fell by **369 ms (14.7%)** and median time to a completed correct reply fell by **345 ms (9.5%)**. The 95% intervals for both speed changes exclude zero. The corresponding accuracy intervals include zero, so these data leave the accuracy gain uncertain.

| Outcome | Baseline | Candidate | Difference |
|---|---:|---:|---:|
| Strict action | 429/450 (95.33%) | 432/450 (96.00%) | +0.67 pp |
| Correct end state | 434/450 (96.44%) | 438/450 (97.33%) | +0.89 pp |
| Strict action and accurate reply | 416/450 (92.44%) | 425/450 (94.44%) | +2.00 pp |
| Commands passing all three times | 134/150 (89.33%) | 136/150 (90.67%) | +1.33 pp |

On the same command and pass, both builds passed 420 times and both failed 9 times. The candidate fixed 12 baseline misses and lost 9 baseline passes.

## Strict accuracy by pass, app and input

| Group | Baseline | Candidate | Difference |
|---|---:|---:|---:|
| Pass 1 | 140/150 (93.33%) | 140/150 (93.33%) | +0.00 pp |
| Pass 2 | 145/150 (96.67%) | 146/150 (97.33%) | +0.67 pp |
| Pass 3 | 144/150 (96.00%) | 146/150 (97.33%) | +1.33 pp |
| Calculator | 84/84 (100.00%) | 81/84 (96.43%) | -3.57 pp |
| Finder | 26/30 (86.67%) | 25/30 (83.33%) | -3.33 pp |
| Google Chrome | 104/108 (96.30%) | 108/108 (100.00%) | +3.70 pp |
| Preview | 57/60 (95.00%) | 60/60 (100.00%) | +5.00 pp |
| Safari | 82/84 (97.62%) | 82/84 (97.62%) | +0.00 pp |
| TextEdit | 76/84 (90.48%) | 76/84 (90.48%) | +0.00 pp |
| First 100 IDs | 286/300 (95.33%) | 289/300 (96.33%) | +1.00 pp |
| Next 50 IDs | 143/150 (95.33%) | 143/150 (95.33%) | +0.00 pp |
| Text | 219/225 (97.33%) | 217/225 (96.44%) | -0.89 pp |
| Speech | 210/225 (93.33%) | 215/225 (95.56%) | +2.22 pp |

## Matched latency

All times are in milliseconds. A negative change means the candidate was faster.

| Measure | Pairs | Baseline median | Candidate median | Change | Baseline p95 | Candidate p95 | Faster pairs |
|---|---:|---:|---:|---:|---:|---:|---:|
| First capture | 442 | 659.0 | 242.5 | -63.20% | 773 | 691 | 391 |
| First tool call | 449 | 982 | 979 | -0.31% | 1,709 | 1,694 | 230 |
| Correct action | 420 | 2,512.5 | 2,144.0 | -14.67% | 4,146 | 3,627 | 342 |
| First tool result | 449 | 2,825 | 2,501 | -11.47% | 3,643 | 3,352 | 356 |
| Complete correct reply | 404 | 3,635.5 | 3,291.0 | -9.48% | 5,532 | 4,979 | 312 |
| Speech start to complete correct reply | 195 | 6,391 | 6,022 | -5.77% | 8,961 | 8,391 | 151 |

A paired bootstrap with 2,000 draws resampled command IDs, retaining all three repetitions. Approximate 95% intervals were -1.33 to +2.89 percentage points for strict action, -0.67 to +4.67 points for strict plus reply, -16.73 to -12.10% for median time to correct action and -11.87 to -6.52% for median time to correct reply. These intervals do not adjust for system load or user activity.

## Why strict accuracy missed the target

The candidate’s 18 failures fell into four groups. No recorded press on the candidate picked a different control in place of the requested one. This distinction matters because an otherwise correct click can fail the benchmark if it leaves the wrong final state.

| Cause | Misses | What happened |
|---|---:|---|
| TextEdit formatting | 6 | Commands 40 and 115 lost italic on the second action in all three passes. A third press restored the requested formatting. All six failed the exact sequence check. |
| Finder menu closed | 5 | Commands 96, 97, 98, 99 and 150 opened the requested menu in pass 1. It was closed at the final check. All 48 Finder trials across both builds after the quiet interval was introduced passed the action check. |
| Lock during a command | 3 | Calculator 20 and TextEdit 32 in pass 3 and Safari 130 in pass 2 were interrupted. The lock also interrupted baseline Preview 42 in pass 3. |
| Blocked or incomplete | 4 | In pass 1, foreground changes stopped Calculator 103 and TextEdit 111 after the first press. A bounds check stopped Safari 71. In pass 2 the model requested confirmation for Calculator 18 instead of pressing Delete. |

Fixing the six formatting failures alone would get the candidate to 438/450 (97.33%). Passing all six formatting cases and all five menu cases would yield 443/450 (98.44%) if every other outcome stayed the same. That is a diagnostic calculation. The run did not demonstrate those gains.

The new model check corrected a reversed direction on Preview 50 in pass 1. The speech transcript said “Zoom Out” and the realtime tool requested Zoom In. The second model selected Zoom Out. The driver pressed it once, and page width fell from 506.67 to 425 points. The logs show no completed standalone `step_done` decision for the new before/after toggle comparison. The live data do not establish its contribution.

## The final 126 trials

The Mac locked during four submissions in the original 774. All four remain failures. On resumption I verified the frozen packages, recordings, model settings and app windows. I submitted only the missing 63 trials per build and checked every field of the previous 774 rows against the checkpoint.

The remaining work comprised five Calculator, 14 TextEdit, 24 Safari and 83 Chrome trials across the two builds. Both builds needed a third press on TextEdit 40. The baseline also stopped at window bounds checks on Chrome 140 and 144. On Chrome 141 the baseline denied a successful click, which counts against its acknowledgment score.

| Resumed submissions only | Baseline | Candidate |
|---|---:|---:|
| Strict action | 60/63 (95.24%) | 62/63 (98.41%) |
| Correct end state | 61/63 (96.83%) | 63/63 (100.00%) |
| Strict action and accurate reply | 59/63 (93.65%) | 62/63 (98.41%) |
| Logged driver presses | 72 | 73 |

The resumed section contains 62 full pairs. Calculator 20 in pass 3 and Chrome 136 in pass 1 each had one side before and one after the pause. Both pairs appear in the full comparison. The before and after rows below include only pairs that ran entirely in the same session.

### Latency by app and session

Each cell shows the baseline median followed by the candidate median. The pair count refers to strict action successes. Capture and reply timings use their own matched measurements. The resumed subset was mostly Chrome, where the speed gain was smaller. In the resumed pairs, the median fell by 47 ms for a correct action and by 91 ms for a completed correct reply.

| Group | Strict pairs | First capture (ms) | Correct action (ms) | Correct reply (ms) |
|---|---:|---:|---:|---:|
| Calculator | 81 | 608 → 193 | 2,490 → 2,021 | 3,715 → 3,176 |
| Finder | 24 | 642.5 → 228.5 | 2,275.5 → 1,914.0 | 3,561.0 → 3,212.5 |
| Google Chrome | 104 | 667.0 → 624.0 | 2,463.0 → 2,379.0 | 3,509 → 3,480 |
| Preview | 57 | 676.0 → 285.5 | 2,649 → 2,374 | 3,737 → 3,505 |
| Safari | 80 | 658.0 → 239.0 | 2,536.5 → 2,040.5 | 3,579.0 → 3,195.5 |
| TextEdit | 74 | 643 → 229 | 2,576.5 → 2,133.0 | 3,665 → 3,237 |
| Before lock | 360 | 659 → 238 | 2,524.0 → 2,122.5 | 3,644 → 3,239 |
| After lock | 59 | 659 → 645 | 2,380 → 2,333 | 3,486.5 → 3,395.5 |

## Execution checks

The baseline logged 500 driver presses and 652 decision calls. The candidate logged 505 presses and 674 decision calls. Neither build logged use of the separate vision pointing fallback. The system capture tool was used on 977/980 baseline and 977/977 candidate capture attempts. The main capture optimization avoids waiting for ScreenCaptureKit on offscreen windows. It still captures fresh pixels for the approved window.

In Chrome, each page ran in an isolated test profile. The runner reset the local page before submission. During setup for the second page the page itself reported no active switches while Accessibility still reported Read as active. Before continuing, I reselected the fixture as its process’s main window, checked a separate test toggle and verified a clear starting state. Setup presses are excluded. No scored trial was repeated.

Of 216 Chrome trials, 214 had independent page event logs. All 241 clicks in those logs were trusted events and matched the driver sequences. The page’s active controls also matched the final Accessibility state in all 214 observations. Page diagnostics were unavailable on baseline 74 in pass 1 and 81 in pass 2. Both trials retained the same scoring rules.

## What changed

- **Window capture.** When the approved window is offscreen, Jarvis uses the system capture tool for that window ID immediately. This avoids waiting for ScreenCaptureKit to enumerate a surface it may never return. The driver rechecks the bound process and window after capture. It discards stale pixels and can capture once more if the same window moved. A replacement window stops the operation.
- **TextEdit.** Jarvis checks the selection and the first setting again before the second press. When the second action clears the first setting, matching evidence from a direct read and the refreshed control tree lets it proceed to the existing guarded repair sooner. The repair still requires the same document window, selection, requested controls and risk check. Both effects must survive together. A separate test with an empty selection reproduced the loss of italic when applying underline or strikethrough. Reversing the order worked in that test, but would violate the requested order.
- **Model assistance.** The decision model can resolve a conflicting zoom direction, a repeated switch in an explicit sequence or a narrow speech mismatch with a unique low-risk switch. It can decline. Explicit conflicting element numbers still block the click. If pixels change but ordinary state checks cannot verify a switch, Jarvis can ask the model to compare frames. A confidence of 0.8 or higher only authorizes another read. Success still requires matching window identity, a refreshed control tree and two stable Accessibility readings. A slow first read showing the expected effect can also get one corroborating read.

## How the comparison works

The [original manifest](strict-click-trials.csv) supplies the 150 prompts, ordered goals, input modes and starting states. Each pass replayed the same 75 text requests and 75 synthetic WAV files. All recordings matched the earlier files byte for byte. Commands 101–150 have appeared in earlier benchmarks. The CSV keeps their original cohort name, `unseen`, for compatibility.

Each app had its own queue. Within each app and browser page, the runner shuffled command IDs with seed 4159 plus the pass number, paired the two builds on each ID and alternated which went first. Passes can overlap across apps. A shared lock serialized driver presses. The runner checked the fixture and reserved each submission once. It could repeat failed setup before submission. Every submitted trial is included.

Each submission used a fresh connected Jarvis session with a grant for one background window, the click tool, OpenAI `gpt-realtime-2.1-mini` for realtime interaction and `gpt-6-luna` for decisions. The pointing fallback was configured with `claude-haiku-5-5`. A local client supplied text or 20 ms microphone frames and consumed the audio response. The scorer kept the expected sequence separate from model input.

The driver pressed real macOS controls via Accessibility in Calculator, Finder, Preview, TextEdit, Safari and Google Chrome. Inputs were limited to approved controls in disposable documents, a test folder, Calculator and local browser pages. Safari images were cropped to the test page and Finder images to the toolbar controls. When a background hit was unavailable, the runner could identify a unique enabled control at that point in the bound window. The driver disabled raw mouse input. This tests background control on these fixtures. It does not estimate general desktop accuracy, pixel-only pointing, live microphone recognition or performance on arbitrary websites.

### Scoring

A strict pass requires the exact ordered sequence, all expected changes together, matching end readings 150 ms apart, no extra monitored activation and no interruption. A repair is an extra press and fails strict scoring even if the final state is correct. The separate end-state score checks the observed result. The runner allowed the same single guarded formatting repair on both builds. The checks cannot detect every transient change between readings.

Strict plus reply also requires a complete, accurate acknowledgment. I checked nonstandard transcripts against the recorded action and state. Denials of a confirmed change, missing steps, wrong positions and claims that a local toggle performed a wider action count against the reply. The reply judgment involves interpretation. The CSV includes the transcripts for review. Strict action scoring is independent of the wording and the controller’s own success flag.

Timings start at text submission or the end of the utterance. Correct action ends at the first observation of the requested effect on a strict pass. Correct reply ends when the realtime provider completes an accurate acknowledgment. The speech-start row includes replay time and 200 ms of leading silence. Fixture setup, connection establishment and physical playback of the response are excluded. Each latency comparison uses only matched measurements, requiring both builds to succeed for the relevant outcome. The p95 uses nearest rank.

### Test conditions

The Mac was in use. Provider calls, capture and state reads could overlap across apps. The runner waited between submissions when the target was in front or machine load exceeded its threshold. Nine of the first 12 Finder trials opened a menu that was closed by the final readings. Other desktop input can dismiss these menus. After those 12 trials the Finder queue waited for a quiet interval before submission, initially up to 90 seconds and later up to 23 seconds. All earlier trials remain in the results. Waiting between commands is outside the measured latency. These results describe an active shared desktop and cannot isolate each individual change.

A [36-submission preliminary run](reliability-preliminary-trials.csv) exposed stalls during an experimental window capture path. It scored 15/17 baseline and 15/19 candidate. I removed that path and restarted both builds from the beginning. The preliminary records are preserved separately because the candidate changed. The main comparison uses only the two frozen packages. Their SHA-256 prefixes are `0a03740613647b77` and `ad2ea1e858ab5020`, respectively, computed over 102 sorted package-relative Python paths, each followed by a null byte, its contents and another null byte.

## Reproduce the scores

The [trial CSV](reliability-trials.csv) contains prompts, transcripts, actions, control states, tool results and latencies. Run this offline from the repository root.

```sh
python3 scripts/report_repeated_clicks.py docs/reliability-trials.csv --intervals
```

The script checks all six entries per command against the manifest, recalculates the state and action scores and checks the recorded acknowledgment judgments for consistency. It makes no provider calls or clicks.
