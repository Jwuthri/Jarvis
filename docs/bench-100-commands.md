# 100 commands in six macOS apps

December 27, 2026 UTC · [All 200 scored trials](100-command-trials.csv)

The new build changed the right controls on 92 of 100 commands and reported the outcome accurately on 80. The baseline scored 90 and 73. Seven commands went from failure to success and five went the other way. Each prompt ran once per build, so the two-point difference in app accuracy is too small to establish a reliable improvement.

Across the 67 commands both builds completed and acknowledged accurately, the median time to finish generating a reply fell by 124 ms. Speech improved from 6.232 s to 5.591 s on 27 such pairs. Text slowed from 5.116 s to 5.347 s on 40. Neither build achieved a verified app change within one second or a final reply within two seconds in these trials.

## Overall results

| Measure | Before | After |
|---|---:|---:|
| Correct final app change | 90 | 92 |
| Correct change and accurate final reply | 73 | 80 |
| Correct change and reply with one successful call per step | 68 | 68 |
| Commands with another click request after all allowed presses | 14 | 4 |
| Commands using vision pointing | 12 | 12 |
| Routing model calls | 98 | 22 |
| All decision model calls | 250 | 162 |

| Timing | Matched commands | Median before | Median after | Median reduction | P95 before | P95 after |
|---|---:|---:|---:|---:|---:|---:|
| First tool call | 98 | 1.165 s | 1.157 s | 0.6% | 2.057 s | 2.193 s |
| Correct app change | 85 | 2.829 s | 2.761 s | 2.4% | 6.272 s | 6.708 s |
| First tool result | 98 | 3.852 s | 3.931 s | -2.1% | 6.929 s | 6.294 s |
| First audio after a result | 95 | 5.168 s | 4.969 s | 3.9% | 8.323 s | 8.257 s |
| Final reply generated, including errors | 97 | 5.984 s | 5.588 s | 6.6% | 11.037 s | 9.887 s |
| Final reply generated, both correct | 67 | 5.500 s | 5.376 s | 2.3% | 7.950 s | 8.168 s |

## Breakdown

Arrows show the baseline followed by the new build. Each section groups the same 100 prompts a different way. Times use only matched commands with the corresponding observation.

| Group | Commands | Correct change | Change and correct reply | Median change | Median reply |
|---|---:|---:|---:|---:|---:|
| Calculator | 20 | 18 → 19 | 17 → 19 | 2.798 s → 2.802 s | 5.626 s → 5.994 s |
| Finder | 6 | 5 → 6 | 0 → 0 | 2.768 s → 2.163 s | 7.223 s → 6.634 s |
| Google Chrome | 22 | 19 → 17 | 16 → 16 | 3.449 s → 2.639 s | 5.954 s → 5.319 s |
| Preview | 14 | 12 → 13 | 5 → 9 | 2.872 s → 3.001 s | 6.607 s → 5.588 s |
| Safari | 18 | 17 → 18 | 17 → 17 | 2.981 s → 2.600 s | 6.080 s → 5.436 s |
| TextEdit | 20 | 19 → 19 | 18 → 19 | 2.796 s → 2.762 s | 5.419 s → 5.777 s |
| Speech | 50 | 43 → 43 | 33 → 34 | 3.371 s → 2.885 s | 6.846 s → 6.011 s |
| Text | 50 | 47 → 49 | 40 → 46 | 2.506 s → 2.255 s | 5.207 s → 5.324 s |
| Duplicate labels | 6 | 6 → 4 | 6 → 4 | 3.853 s → 2.115 s | 5.793 s → 5.159 s |
| Finder menus | 6 | 5 → 6 | 0 → 0 | 2.768 s → 2.163 s | 7.223 s → 6.634 s |
| Icons | 9 | 8 → 8 | 7 → 6 | 2.640 s → 3.035 s | 4.189 s → 6.513 s |
| Two-step commands | 9 | 7 → 5 | 6 → 4 | 4.252 s → 5.036 s | 7.670 s → 8.086 s |
| Simple labels | 58 | 54 → 58 | 51 → 58 | 2.869 s → 2.619 s | 5.500 s → 5.374 s |
| Preview toolbar | 12 | 10 → 11 | 3 → 8 | 2.872 s → 2.437 s | 6.870 s → 4.983 s |

## What needs work

- All 58 simple labels worked on the new build. Accuracy on duplicate labels dropped from six to four out of six. In Chrome commands 82 and 86, Jarvis hit the top control when the user requested the bottom control. A successful toggle confirmed that something changed but failed to catch the wrong row.
- Two-step commands fell from seven to five successes out of nine. The new build missed the second Calculator digit on 20. Both builds pressed the intended TextEdit controls on 40, but Italic was off at the end. Neither completed Chrome command 92, and the new build missed 94.
- The other two new-build misses were 50, where the model selected Zoom instead of Preview, and 91, where the Refresh control did not remain on. All six Finder menus opened on the new build, but capture failures after the press left all six without a correct acknowledgment.
- The new build was quicker on 44 of 85 shared app successes. The median of the individual time savings was 40 ms. The slowest 5% still took about 6.7 seconds or more. At least one successful capture took two seconds or longer on 51 baseline trials and 46 new trials. Inactive desktops, capture retries, concurrent trials and network variability can outweigh the routing savings.
- There were 104 baseline and 103 new-build control activations in the scored trials. The test harness used the accessibility tree fallback in 96 and 97 trials respectively, including every trial that pressed a control. Those figures include lookups during verification. The timing and accuracy apply to this guarded background setup.

## What ran

The baseline was a snapshot of the working tree containing the [verified click changes](bench-verified-clicks.md). The new build shortened the live instructions and click tool description, skipped model routing for simple explicit clicks in automatic mode, started reading controls during the first approved background capture and read the initial control value alongside the risk check. The driver still waits for approval and the risk decision. The changes were measured together.

Both builds used the same 50 text prompts and 50 speech recordings, alternating which build ran first within each input mode. Every prompt started in a fresh connected Jarvis session with an approved test app. Separate apps ran concurrently. Each app ran its two builds sequentially. Setup checked the process, window, and target state before sending input. Failed connections and setup checks were retried before submission. Refusals, missing responses and capture failures counted. Two copies of the Chrome runner briefly operated on the same window. I discarded the affected block (one new-build run and two overlapping baseline runs for command 91, plus two overlapping new-build runs for 92) and repeated both pairs in isolation. No other scored command was replaced. Requested switches were reset, but unrelated controls, window contents and PDF zoom levels could differ. The CSV includes both snapshots of the measured controls.

- OpenAI `gpt-realtime-2.1-mini` processed the typed prompts and the same 24 kHz macOS synthesized speech sent in real time. OpenAI `gpt-6-luna` handled decision calls, with Anthropic `claude-haiku-5-5` for vision pointing when needed. Only the click tool was exposed. A missing app name defaulted to the assigned app. Other apps were blocked.
- The macOS background driver pressed live controls through Accessibility. A test guard allowed only plain left clicks on permitted controls in the assigned test window, at most one activation per step and no repeated control in a command. A wrong permitted control could still be pressed. No foreground mouse events were allowed. An extra request was counted when the model asked to click again after all allowed activations. The guard prevents inferring the unguarded duplicate-click rate.
- On another desktop, system hit testing can miss the app or return the menu bar. In that case the harness checked for a unique enabled control at the same point in the test window's accessibility tree. It never moved the point to the expected answer. This adapter and the window guards are specific to this experiment.
- Calculator used its display. TextEdit used formatting controls in a disposable RTF. Preview used a temporary PDF, checking page width for zoom and control values for toggles. Chrome and Safari used local test pages with real checkboxes and toggle buttons. Repeated labels have suffixes `:1` for top and `:2` for bottom. Finder used a temporary directory, showing only the two toolbar controls and checking for an open menu. The menu was dismissed after each trial. Safari images were restricted to the test page.
- This is a click benchmark. It excludes scroll gestures, personal Notes and Calendar data, blocked System Settings, general tool selection and foreground pointing. The new speech-start refresh for an already running idle job was covered by unit tests. Fresh sessions do not measure its benefit.

## How to read the results

The timer starts at text submission or the end of the speech fixture. It excludes connection setup, user speaking time, microphone capture and speaker playback. The press times record the driver's return from each activation. The change time is the first observation of the expected state after the required presses, retained only if the exact controls were activated in order and the final state also matched. Checks ran roughly every 15 ms plus the time needed to read the app. A missing timing stays blank.

A correct acknowledgment requires a correct change and a completed final reply that accurately acknowledges the outcome. I reviewed the transcripts, including cases where the app changed but the reply denied success, claimed it was already done or only announced future work. A clean completion also requires exactly one successful tool call per requested step. For example, I did not credit the claim that Chrome had zoomed out on command 90 or that the page had refreshed on 91. Those controls only changed their pressed state. A response can finish with an error. Reply timing includes those errors but excludes missing final replies. First audio after a result may precede a retry or a second step. All latency comparisons use the same command IDs on each side, with a separate denominator for each metric. P95 uses the nearest rank.

The [trial data](100-command-trials.csv) includes the prompt, final transcript, model requests, state checks, activation order, decision calls and elapsed milliseconds. A vertical bar separates multiple values in a cell. Run the summary locally without API calls or clicks.

```sh
python3 scripts/report_click_benchmark.py
python3 scripts/report_click_benchmark.py --input speech
python3 scripts/report_click_benchmark.py --app "Google Chrome"
```
