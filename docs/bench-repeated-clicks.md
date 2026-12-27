# Repeated live click benchmark

**All 900 trials are complete.** Each of 150 commands ran three times on each frozen build. The candidate passed **428/450 strict trials (95.11%)**, six more than the baseline. Exceeding 98% required 442 passes, leaving a shortfall of 14. The clearest improvement was in completed replies. The candidate delivered 40 more correct actions with accurate acknowledgments, and the median time to finish a correct reply fell by 489 ms.

| Outcome | Baseline | Candidate | Difference |
|---|---:|---:|---:|
| Strict action | 422/450 (93.78%) | 428/450 (95.11%) | +1.33 pp |
| Correct end state | 423/450 (94.00%) | 434/450 (96.44%) | +2.44 pp |
| Strict action and accurate reply | 375/450 (83.33%) | 415/450 (92.22%) | +8.89 pp |
| Logged app presses during commands | 488 | 500 | +12 |

| Pass | Baseline strict | Candidate strict | Baseline strict and reply | Candidate strict and reply |
|---|---:|---:|---:|---:|
| 1 | 144/150 (96.00%) | 142/150 (94.67%) | 129/150 | 140/150 |
| 2 | 139/150 (92.67%) | 144/150 (96.00%) | 125/150 | 142/150 |
| 3 | 139/150 (92.67%) | 142/150 (94.67%) | 121/150 | 133/150 |

Both builds passed 412 pairs and missed 12. The candidate alone passed 16, and the baseline alone passed 10. Two baseline attempts lost their end readings when the Mac locked (Calculator 108 on pass 3 and Safari 128 on pass 2). Both remain failures. Excluding those two pairs for a sensitivity check reduces the strict advantage to 4/448, or 0.89 percentage points.

## End-to-end latency

| Stage | Matched pairs | Median baseline | Median candidate | p95 baseline | p95 candidate |
|---|---:|---:|---:|---:|---:|
| First screen capture | 442 | 706 ms | 714.5 ms | 1,505 ms | 1,570 ms |
| First tool call | 447 | 990 ms | 1,011 ms | 1,716 ms | 1,639 ms |
| First tool result | 437 | 3,132 ms | 3,126 ms | 6,719 ms | 6,537 ms |
| Correct action | 412 | 2,754 ms | 2,717 ms | 5,876 ms | 5,607 ms |
| Completed correct reply | 362 | 4,411.5 ms | 3,922.5 ms | 7,171 ms | 6,698 ms |
| Start of speech to completed correct reply | 167 | 7,187 ms | 6,634 ms | 10,775 ms | 9,308 ms |

The candidate completed correct replies faster in 259/362 matched successes. The median fell 11.1% from submission or the end of speech and 7.7% from the start of speech. Median time to correct action fell by 37 ms (1.34%), with 193/412 individual pairs faster. The baseline used the system capture fallback on 1,037/1,044 attempts, and the candidate on 990/992.

A paired bootstrap sampled command IDs with replacement 2,000 times, keeping all repetitions together. Approximate 95% intervals were −0.89 to +3.78 percentage points for strict accuracy, +5.11 to +12.89 points for strict plus reply, −2.86% to +1.69% for median action time and −13.33% to −8.85% for median reply time. The evidence supports better, faster replies. The smaller strict accuracy and action latency differences remain uncertain. These intervals do not account for changes in system load.

## The final 130 trials

I retained all 770 records from before the lock and submitted exactly 65 additional commands per build. The resumed portion covered 27 Chrome, 13 Safari, 13 TextEdit and 12 Calculator pairs. It had a different command mix and substantially higher system load than the first portion. Window reads failed intermittently, and several actions exhausted their observation window.

| Resumed portion only | Baseline | Candidate |
|---|---:|---:|
| Strict action | 56/65 (86.15%) | 55/65 (84.62%) |
| Correct end state | 57/65 (87.69%) | 56/65 (86.15%) |
| Strict action and accurate reply | 43/65 (66.15%) | 47/65 (72.31%) |
| Median correct action, 50 matched successes | 3,589.5 ms | 3,819.5 ms |
| Median completed correct reply, 35 matched successes | 5,379 ms | 5,160 ms |

The candidate's strict result fell from 373/385 (96.88%) at the checkpoint to 428/450 (95.11%). Ten of its 22 misses came in these last 65 attempts. The baseline missed nine of its last 65. The CSV records the one-minute load average and start timestamp of each submission. The resumed rows are the last 130 by start timestamp.

## Strict results by group

| Group | Matched pairs | Baseline passes | Candidate passes |
|---|---:|---:|---:|
| Calculator | 84 | 79 | 81 |
| Finder | 30 | 30 | 30 |
| Google Chrome | 108 | 102 | 102 |
| Preview | 60 | 59 | 59 |
| Safari | 84 | 77 | 79 |
| TextEdit | 84 | 75 | 77 |
| First 100 IDs | 300 | 284 | 287 |
| Next 50 IDs | 150 | 138 | 141 |
| Speech | 225 | 205 | 214 |
| Text | 225 | 217 | 214 |

Speech gained nine strict passes while text lost three. For example, the spoken Chrome command 74 was transcribed as “Archive” instead of “Archived” on every pass. The baseline never pressed that checkbox. The candidate consulted the decision model and succeeded twice. Finder was perfect for both builds, so this comparison shows no measured Finder gain.

## Why the candidate missed the target

- **TextEdit** required a third press on commands 40 and 115 in every pass. The second formatting action turned italic off, and Jarvis restored it. All six finished correctly. The extra presses still failed strict scoring. On command 110 in pass 3, Jarvis pressed Align Right but the final reading failed.
- **Calculator** had three misses in pass 3. Commands 1 and 17 ended without a completed press. On command 20 the first digit took 21 seconds and the second never arrived.
- **Safari** had three misses in pass 1. The Rows press on command 60 returned after 26.7 seconds, command 67 lacked an end reading, and command 71 stopped after Urgent with Rows unfinished. In pass 2, command 125 timed out. In pass 3, command 131 stopped after Weekly.
- **Chrome** missed three commands in pass 1. Command 74 timed out, 79 left an additional Inspect toggle active and 82 failed the window bounds check. In pass 2, command 138 suffered a disagreement between the page and Accessibility, 145 failed a bounds check and 146 was blocked when Chrome came to the front.
- **Preview** heard “Zoom Out” correctly on command 50 in pass 3, but the realtime model requested Zoom In. The baseline zoomed in. The candidate blocked the conflicting click and did not complete the request.

The strongest recurring opportunity for strict accuracy is to preserve the first TextEdit setting through the second press. Even a perfect fix for those six cases alone would leave the build below the goal. The next priority is reliable window and control state reads under load. Retrying a click solely because a read failed could reverse a successful toggle. The Chrome page log illustrates that risk.

## Trial design

I froze the workspace twice, immediately before and after the controller changes. The baseline matches the controller used for the [previous 150-command run](bench-strict-clicks.md). This comparison uses new measurements from both builds. The 50 commands introduced in that earlier test have now been seen by both builds.

Each build got three passes over all 150 commands, including 75 text commands and the same 75 WAV files per pass. The manifest, goal order and starting states match [the earlier CSV](strict-click-trials.csv). Each utterance used the original synthetic recording in 20 ms microphone frames, with 200 ms of leading silence. In each app and browser page, I shuffled the IDs using Python's Random with seed 4159 plus the pass number. The two builds ran back to back for each command, alternating which went first. Each app had a separate queue. Different apps could overlap provider waits and screen reads. A shared lock serialized driver presses. Pass numbers refer to the repetition within each app, so they overlap in wall time.

The benchmark used a fresh connected Jarvis session with the click tool, a session grant for one background window and the actual OpenAI realtime and decision providers (`gpt-realtime-2.1-mini` and `gpt-6-luna`). The pointing fallback was configured with Anthropic `claude-haiku-5-5`. The baseline logged 645 decision calls and two trials with vision usage. The candidate logged 652 decision calls and no vision usage. A local in-memory client supplied the request and consumed the audio stream. The runner had the expected controls. No model saw the answer key. Each command was reserved before input and could be submitted only once per build and pass. A setup failure before submission could be retried. After submission all failures, timeouts and missing end readings count.

These were macOS Accessibility activations in live Calculator, Finder, Preview, TextEdit, Safari and Chrome. The driver allowed only benign controls in disposable documents, a test folder and local test pages. The original window, app, foreground status and geometry were checked around actions. The Safari capture was cropped to the test page and Finder to the relevant toolbar controls. A missing background hit could be resolved through a unique enabled control at the same point in the approved window. The runner disabled raw mouse injection. This measures background app control and does not establish accuracy for arbitrary pixel-only clicks, unrelated sites or spontaneous human speech.

### What changed

- **Finder** can return the desktop when a hidden window's toolbar is queried by position. On a desktop group backed by the Finder scroll area, the controller checks the hidden Finder process, main window and toolbar, rejects sheets and modal windows and requires a unique enabled menu with an AXPress action in that window. A conflicting ordinary hit still blocks input.
- **Recovery** rechecks uncertain effects. A two-step TextEdit request may restore one lost formatting setting after confirming the same window, text selection, explicitly requested controls and current values. The repair passes through the risk check and normal input path and verifies both settings again. It cannot retry an arbitrary action, press an unrelated extra switch or override a request to click exactly once.
- **Speech and replies** use the decision model for a second opinion on a unique, low-risk checkbox matching a dropped word ending. The model can decline. For verified scoped clicks the controller constructs an acknowledgment from the observed effects. The realtime response for a single completed click result is asked to read that line with further tool calls disabled. Intermediate steps still allow the next click. Scoring uses what the voice model actually said.
- **Paired benchmarking** compares each request with its counterpart in the same pass, retains misses and measures both the strict sequence and the end state. The checks are independent of the controller's own success message.

### Scoring and timing

A **strict pass** requires exactly the expected press sequence, all requested effects present together, identical end readings 150 ms apart, no interruption and no unrequested monitored control newly active. An additional press to repair a confirmed loss still fails this rule. Both builds were allowed the same narrow exception to the runner's press limit for one independently checked formatting repair. **Correct end state** counts the observed result separately, even if the sequence failed. Checks cover the monitored controls and cannot rule out transient changes between readings.

**Strict plus reply** additionally requires a finished, accurate acknowledgment. I compared final transcripts against the measured state and reviewed nonstandard replies for denials, missing steps, wrong positions and claims beyond a local toggle. Claims that switching on a local button actually refreshed the page or rearranged the board count against the reply. This metric includes judgment. The CSV preserves the transcripts.

Timings start at text submission or the end of the utterance. Correct state ends at the first observed requested state on a strict pass. Correct reply ends when the realtime provider finished the correct acknowledgment. The speech-start metric adds the actual replay duration. Connection setup, fixture reset and physical speaker playback are excluded. Capture time measures just the capture operation. Each metric uses only pairs with measurements on both sides and, for state and correct reply, success on both sides. The p95 is nearest rank. Medians across different stages cannot be added.

### Benchmark conditions

Early in the run the Mac was under heavy load, including unrelated work. Capture frequently timed out and used the system fallback. One Safari Rows press returned after the observation deadline, and a separate trial lost the final Accessibility reading. I retained those trials, reduced concurrent work and then paused new submissions during the spike. Later the queues waited between submissions under load and resumed in stages. All timings are real elapsed times, including the impact of contention. The adjacent pairing helps compare builds. This is not an isolated idle-machine latency measurement.

After the first four Chrome submissions, Inspect was still on alongside Compact in one trial. The controller flagged the extra switch. The setup had struggled to clear it. I kept those records, switched to a fresh isolated Chrome profile with background throttling reduced and used the test page's DOM to clear controls only before submission. I also logged page events after the change. Scored clicks still went through Jarvis and macOS. The page log was diagnostic only. It was available for 211 of 216 trials. The first four preceded logging and one later read failed. The trusted click sequence matched the driver log in all 211 available records. This check concerns the presses, independent of the resulting state. Both builds used the same starting checks and independent Accessibility end readings.

After submission 770, macOS locked. The two interrupted baseline attempts remained failures. I checked the saved commands, starting states, recordings and model settings before continuing, with the same frozen builds. The working tree changed during the benchmark. I verified the 99 Python files in each frozen Jarvis package against the saved checkpoint. These results describe the frozen builds. The SHA-256 prefixes for the baseline and candidate were `808cee7fa7ec7048` and `96ae9f9f5ecedb0f` respectively, computed over each sorted package-relative Python path, a null byte, its contents and another null byte. The display size changed during the pause. I restored the Safari test window to 1,280 × 705 points and shifted the crop on screen by the same offset as the window, keeping the same 686 × 377 region relative to the page. The Chrome board reopened in a new isolated profile.

The resumed queues checked window responsiveness before accepting more work during sustained load. The initial readiness check included a screen capture. I replaced it with checks of the app state and window geometry to reduce extra capture work. These checks did not change the controllers, scoring, or in-trial time limits. Some reads still timed out. A Chrome foreground change blocked one candidate command. New Chrome trials waited while Chrome was in front. For the last 29 submissions, I also waited for the foreground app to stay stable before starting setup. The timed portion and scoring stayed unchanged.

In both builds on Chrome command 138 in pass 2, the page recorded a trusted Night click and showed the button active, but the two end readings in Accessibility reported it off. I kept both strict failures, reselected the test window as the main window of its process and confirmed the page and Accessibility agreed on a separate setup toggle. On Calculator command 2 in pass 3, the baseline left 8 on the display, but a window check failed before the driver could log a completed press. This counts toward the observed end state only.

## Offline audit

The [900 trial records](repeated-click-trials.csv) contain the prompts, transcripts, requested and actual actions, tool results, observed states and latencies. From the repository root, run the following offline.

```sh
python3 scripts/report_repeated_clicks.py --intervals
```

This verifies the six entries for every ID against the original manifest, recomputes the action and end-state outcomes, checks consistency with the recorded acknowledgment judgments and prints the matched latency comparisons. It does not send provider requests or click anything.
