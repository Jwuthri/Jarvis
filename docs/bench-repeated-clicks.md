# Repeated live click benchmark

**Interim result, 385 of 450 matched pairs.** The candidate achieved **96.88% strict accuracy**. That is 7 more strict passes than the baseline in 385 attempts. It did not meet the goal of more than 98%. Even if all 65 remaining candidate attempts succeed, its ceiling is 438/450 (97.33%). The goal requires at least 442/450.

The Mac locked after 770 submissions. Each build ran all 150 commands once, 134 twice and 101 three times. The 65 remaining pairs are 27 Chrome, 13 TextEdit, 13 Safari and 12 Calculator. This means the pooled estimates weight some commands more heavily than others. The first pass is the only complete comparison, and the candidate lost two strict passes in that pass.

| Outcome | Baseline | Candidate | Difference |
|---|---:|---:|---:|
| Strict action | 366/385 (95.06%) | 373/385 (96.88%) | +1.82 pp |
| Correct end state | 366/385 (95.06%) | 378/385 (98.18%) | +3.12 pp |
| Strict action and accurate reply | 332/385 (86.23%) | 368/385 (95.58%) | +9.35 pp |
| Actual app presses during commands | 420 | 435 | +15 |

| Pass | Pairs | Baseline strict | Candidate strict | Baseline strict and reply | Candidate strict and reply |
|---|---:|---:|---:|---:|---:|
| 1 | 150 | 144 (96.00%) | 142 (94.67%) | 129 | 140 |
| 2, partial | 134 | 126 (94.03%) | 132 (98.51%) | 116 | 131 |
| 3, partial | 101 | 96 (95.05%) | 99 (98.02%) | 87 | 97 |

Both builds passed 362 pairs and missed 8. The candidate alone passed 11, and the baseline alone passed 4. Two baseline trials lost their end readings during screen lock (Calculator 108 on pass 3 and Safari 128 on pass 2). Both remain failures. Excluding both pairs for a sensitivity check reduces the strict advantage to 5/383, or 1.31 points.

## Latency

| Stage | Matched pairs | Median baseline | Median candidate | p95 baseline | p95 candidate |
|---|---:|---:|---:|---:|---:|
| First screen capture | 380 | 699 ms | 701 ms | 1,048 ms | 993 ms |
| First tool call | 383 | 953 ms | 1,007 ms | 1,710 ms | 1,641 ms |
| First tool result | 380 | 3,070 ms | 3,090 ms | 4,398 ms | 4,396 ms |
| Correct action | 362 | 2,706 ms | 2,683 ms | 4,848 ms | 4,675 ms |
| Completed correct reply | 327 | 4,354 ms | 3,897 ms | 6,523 ms | 6,111 ms |
| Start of speech to completed correct reply | 149 | 7,110 ms | 6,539 ms | 9,751 ms | 9,047 ms |

The candidate completed correct replies faster in 236/327 matched successes. The median fell by 457 ms (10.5%). The median time to correct action fell by only 23 ms (0.85%), and just 171/362 actions were faster. Screen capture fell back 865/870 times on the baseline and 848/850 times on the candidate. Capture latency was effectively unchanged.

A paired bootstrap sampled command IDs with replacement 2,000 times, keeping all available repetitions together. The approximate 95% intervals were −0.26 to +4.08 points for strict accuracy, +5.73 to +13.54 points for strict plus reply, −2.72% to +2.25% for median action time and −12.97% to −8.60% for median reply time. The evidence is strongest for better, faster replies. These intervals cannot account for missing trials or system load.

## Where the builds differed

| Group | Matched pairs | Baseline strict | Candidate strict |
|---|---:|---:|---:|
| Calculator | 72 | 68 | 72 |
| Finder | 30 | 30 | 30 |
| Chrome | 81 | 78 | 78 |
| Preview | 60 | 59 | 59 |
| Safari | 71 | 67 | 68 |
| TextEdit | 71 | 64 | 66 |
| First 100 IDs | 280 | 267 | 271 |
| Next 50 IDs | 105 | 99 | 102 |
| Speech | 185 | 172 | 179 |
| Text | 200 | 194 | 194 |

All seven net strict gains came from spoken requests. For example, the transcript for Chrome command 74 dropped the last letter of “Archived” in every pass. The baseline never pressed the checkbox. The candidate consulted the decision model and succeeded twice. Finder was perfect in both builds in this comparison, so there is no measured Finder gain here.

### The 12 candidate strict misses

- **Five TextEdit repairs** on commands 40 and 115. Turning on strikethrough or underline cleared italic. Jarvis restored italic in each case. All five had the requested end state and an extra press. Preventing the loss on the second press is the largest single opportunity for strict accuracy.
- **Three Safari trials** on pass 1. The Rows press on command 60 returned after 26.7 seconds. Command 67 lacked a final reading. Command 71 stopped after Urgent when verification failed, leaving Rows unfinished.
- **Three Chrome trials** on pass 1. Command 74 timed out without a press, 79 had an unexpected active Inspect control and 82 failed the window bounds check.
- **One Preview trial** on pass 3. The transcript correctly said “Zoom Out” for command 50, but the realtime model requested Zoom In. The baseline zoomed in. The candidate blocked the conflicting click and did not complete the request.

Five other candidate trials passed strict scoring but missed the reply criterion. These were three Finder Group menus, one Calculator foreground change and one Safari state that appeared unconfirmed to Jarvis. The independent verifier observed the correct action in all five.

## Trial design

I froze the workspace twice, immediately before and after the controller changes. The baseline matches the controller used for the [previous 150-command run](bench-strict-clicks.md). This comparison uses new measurements from both builds. The 50 commands introduced in that earlier test have now been seen by both builds.

The plan called for each build to make three passes over all 150 commands, including 75 text commands and the same 75 WAV files per pass. The manifest, goal order and starting states match [the earlier CSV](strict-click-trials.csv). Each utterance used the original synthetic recording in 20 ms microphone frames, with 200 ms of leading silence. In each app and browser page, I shuffled the IDs using Python's Random with seed 4159 plus the pass number. The two builds ran back to back for each command, alternating which went first. Each app had a separate queue. Different apps could overlap provider waits and screen reads. A shared lock serialized driver presses. Pass numbers refer to the repetition within each app, so they overlap in wall time.

The benchmark used a fresh connected Jarvis session with the click tool, a session grant for one background window and the actual OpenAI realtime and decision providers (`gpt-realtime-2.1-mini` and `gpt-6-luna`). The pointing fallback was configured with Anthropic `claude-haiku-5-5`. The baseline used vision once. The candidate did not need it. The decision model ran 545 times for the baseline and 565 times for the candidate. A local in-memory client supplied the request and consumed the audio stream. The runner had the expected controls. No model saw the answer key. Each command was reserved before input and could be submitted only once per build and pass. A setup failure before submission could be retried. After submission all failures, timeouts and missing end readings count.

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

After the first four Chrome submissions, Inspect was still on alongside Compact in one trial. The controller flagged the extra switch. The setup had struggled to clear it. I kept those records, switched to a fresh isolated Chrome profile with background throttling reduced and used the test page's DOM to clear controls only before submission. I also logged page events after the change. Scored clicks still went through Jarvis and macOS. The page log was diagnostic only. Both builds used the same starting checks and independent Accessibility end readings.

## Offline audit

The [770 trial records](repeated-click-trials.csv) contain the prompts, transcripts, requested and actual actions, tool results, observed states and latencies. From the repository root, run the following offline.

```sh
python3 scripts/report_repeated_clicks.py --partial --intervals
```

The default mode requires all six entries for every ID. The partial mode still requires both builds for each submitted pair. It verifies the requests against the original manifest, recomputes the action and end-state outcomes, checks consistency with the recorded acknowledgment judgments and prints the matched latency comparisons. It does not send provider requests or click anything.
