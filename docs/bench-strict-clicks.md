# Jarvis strict click benchmark on 150 real-app commands

**138/150 strict actions (92%). The target was at least 148/150 to exceed 98%.** The updated controller scored 91/100 on the original commands, down two percentage points from the previous follow-up. The 50 new commands scored 47/50. On the same successful requests, the median time to the correct state increased 12.0% and the median time to a correct reply increased 12.7%.

Jarvis made 161 real Accessibility presses across 142 commands. Every recorded press matched the requested sequence. Eight commands had no press, two lost a required earlier effect and two ended with an extra active control. All 12 positional requests passed, including six with previously unseen labels. The first table uses all successes within each group. Only the second table pairs identical commands.

| Commands | Strict action | Action plus reply | Median correct state | Median correct reply |
|---|---:|---:|---:|---:|
| Previous follow-up | 93/100 (93.0%) | 91/100 (91.0%) | 2.007 s | 3.367 s |
| Same 100 | 91/100 (91.0%) | 83/100 (83.0%) | 2.172 s | 3.738 s |
| Unseen 50 | 47/50 (94.0%) | 43/50 (86.0%) | 2.030 s | 3.653 s |
| All 150 | 138/150 (92.0%) | 126/150 (84.0%) | 2.112 s | 3.678 s |

## Matched latency on the original commands

| Measure | Pairs | Previous median | New median | Time change | Previous p95 | New p95 | Faster pairs |
|---|---:|---:|---:|---:|---:|---:|---:|
| First tool call | 100 | 1.019 s | 1.051 s | +3.1% | 1.728 s | 1.813 s | 47 |
| First capture | 99 | 0.245 s | 0.252 s | +2.9% | 0.376 s | 0.821 s | 24 |
| Correct state | 86 | 1.945 s | 2.1775 s | +12.0% | 3.210 s | 4.383 s | 31 |
| First tool result | 100 | 2.2565 s | 2.387 s | +5.8% | 2.965 s | 3.568 s | 41 |
| Correct reply | 78 | 3.319 s | 3.739 s | +12.7% | 4.611 s | 6.443 s | 28 |
| Speech start to correct reply | 37 | 5.850 s | 6.436 s | +10.0% | 8.686 s | 9.540 s | 13 |

Time change is relative to the previous median. A positive value means slower. The speech-start row includes the entire replayed utterance and its 200 ms leading silence.

Calculator accounted for much of the slowdown. On its 19 matched successes, median time to the correct state rose from 2.016 to 2.868 seconds. On the other 67 pairs it rose from 1.937 to 2.003 seconds. Eight of the nine first captures over 500 ms on the original commands were in Calculator. System load was unusually high early in the run, and the automated suite ran concurrently with part of the benchmark. The timings cannot separate machine load from controller and provider effects.

Across all 150 requests the median correct response from the start of speech was 6.430 seconds (61 correctly acknowledged voice commands). Measured from the end of input, the p95 for a correct state was 4.383 seconds and the p95 for a completed correct reply was 6.318 seconds.

## Results by app, input and command type

| Subset | Previous strict | Repeated strict | Unseen strict | Total strict | Total with correct reply |
|---|---:|---:|---:|---:|---:|
| Calculator | 20/20 | 19/20 | 8/8 | 27/28 | 26/28 |
| Finder | 5/6 | 0/6 | 4/4 | 4/10 | 3/10 |
| Google Chrome | 18/22 | 21/22 | 12/14 | 33/36 | 24/36 |
| Preview | 14/14 | 14/14 | 6/6 | 20/20 | 20/20 |
| Safari | 17/18 | 18/18 | 10/10 | 28/28 | 27/28 |
| TextEdit | 19/20 | 19/20 | 7/8 | 26/28 | 26/28 |
| speech | 46/50 | 44/50 | 24/25 | 68/75 | 61/75 |
| text | 47/50 | 47/50 | 23/25 | 70/75 | 65/75 |
| ambiguous | 2/6 | 6/6 | 6/6 | 12/12 | 10/12 |
| dropdown | 5/6 | 0/6 | 4/4 | 4/10 | 3/10 |
| icon | 9/9 | 9/9 | 3/3 | 12/12 | 10/12 |
| sequence | 8/9 | 8/9 | 9/10 | 17/19 | 14/19 |
| single | 57/58 | 56/58 | 21/23 | 77/81 | 73/81 |
| toolbar | 12/12 | 12/12 | 4/4 | 16/16 | 16/16 |

The app, input and command-type sections each partition the same trials. The ambiguous cases use top and bottom positions to distinguish controls with identical labels.

## What failed

| Commands | Observed outcome |
|---|---|
| 8, Calculator | The fixture guard could not reconcile the window bounds. The display stayed at 0. No press was sent. |
| 40 and 115, TextEdit | Both requested presses landed in order. Italic switched off after Strikethrough or Underline. The controller detected the earlier lost state, read again and reported partial completion. The voice replies focused on the second control. |
| 74, Chrome | Speech changed “Archived” to “Archive.” These have different pronunciations. Jarvis requested clarification without pressing anything. |
| 95–100, Finder | The hit test rejected both toolbar targets as covered. No presses were sent. The four new Finder requests later opened the correct menus. |
| 134 and 135, Chrome | The only logged presses were Blue and Drafts respectively, but Recent was also on in the final readings. The controller caught the extra switch both times, reported partial completion and did not press again. |

The Chrome setup had trouble clearing Recent before both failures. The submitted trials started with all 19 controls read as off. A delayed reset or stale Accessibility value is possible. The logs do not identify the cause. I reopened the same local page in another isolated Chrome profile before submitting 136 and retained both failures. The previous run had a similar problem on commands 82–85, which passed here. Those four recoveries alone cannot establish a controller improvement.

On Safari 60 the real speech transcript again said “rose.” This time the controller activated Rows once and left the other controls off. The voice model then said that it had clicked the wrong control. That earns the strict action point and loses the acknowledgment point.

During the Finder failures, macOS returned an Accessibility group the size of the display at both button centers while the test window was hidden. The toolbar tree still listed the two controls. The guard refused to click through the mismatch. The last four trials ran on the same window without a controller change. The precise cause of the transition is unknown.

Twelve strict successes lost the reply point. On 10 the voice model denied an observed Calculator change. On 60 it contradicted the correct spoken-label recovery. On 79, 80, 87, 91, 93, 94, 141 and 142 it inferred changes to the layout, mode, bookmark or page beyond the test toggle. On 146 it omitted the first step, and on 148 it left the open menu unconfirmed. The acknowledgment score involves manual judgment. I treated a statement that a layout option was selected as supported and a claim that the view itself changed as unsupported. The historical reply flags are preserved as published.

The run recorded 182 click tool calls, 207 decision requests and 363 capture attempts including two system fallbacks on 16. No trial required the visual pointing model. The model requested another click after the last activation on 10, 148 and 150. No extra press was issued. Estimated realtime usage was $0.75, excluding the decision provider.

## Priorities before rollout

1. Diagnose the mismatch between Finder's window-local controls and the desktop hit test. Check the owning window again immediately before acting. Preserve the refusal when ownership cannot be proven.
2. Verify Chrome reset stability with an independent page event log, and isolate the TextEdit formatting interaction. The four state failures would remain even with perfect Finder performance.
3. Have the voice response state exactly which controls changed and which earlier states were lost. Profile slow captures under controlled load before adding retries.

## What changed

- **Speech.** After a missing label and a fresh look, Jarvis can match an English word to a single visible control with exactly the same pronunciation in CMUdict. This requires a spoken, explicit request and a low-risk checkbox with a readable state. An exact label takes priority. Conflicting element IDs, multiple matches and ambiguous pronunciations prevent correction.
- **Verification.** During an explicit sequence, Jarvis checks whether earlier toggles still have their verified values. It also compares visible switches before and after the click to catch other controls turning on.
- **Recovery.** A missing target or an uncertain effect can trigger one fresh read of the same window. If the read still fails, Jarvis reports uncertainty or partial completion and guards against a duplicate press. A read alone cannot restore a lost toggle.

## How to interpret the run

The controller was frozen before writing the 50 new commands. Commands 1–100 reuse the previous prompts, speech recordings, expected actions and starting states. Commands 101–150 are new prompts for the same six apps. They include new browser labels, positions, combinations and wording. Some ask for the same underlying action. The original 50 WAV files were byte-identical to the reference recordings. This tests generalization within the fixtures. It does not measure novel apps, real user voices or arbitrary desktop tasks.

Each cohort is half text and half recorded synthetic speech. Trials ran serially, grouped by app, original commands before new ones within each app. The runner checked the starting state and reserved each ID before submission. Once submitted, an attempt counted even if it failed. Each request used a fresh connected Jarvis session with only the click tool enabled and access preapproved to an isolated window. The runner supplied the prompt or replayed 24 kHz audio in 20 ms microphone frames. Only the fixture runner had the expected actions.

The live providers were OpenAI `gpt-realtime-2.1-mini` for speech and tool calls and `gpt-6-luna` for decisions. Anthropic `claude-haiku-5-5` was configured for visual pointing when needed. The runner targeted Calculator, TextEdit, Preview, Safari, Chrome and Finder through the real background driver using macOS Accessibility presses. It allowed one activation per requested step and blocked duplicate presses and actions outside the fixture. Browser tasks used local test pages. When a background hit was missing on another desktop, the fixture adapter could resolve a single enabled control containing the same point. It did not substitute a control for a conflicting hit. Safari screenshots were restricted to the page and Finder screenshots to the tested toolbar controls. The harness disabled raw mouse input. The results cover background control activation. They do not measure physical pointer movement or pixel-only pointing.

A **strict action** requires exactly the right activations in order, the requested effects present at the end, two matching end readings 150 ms apart and no other monitored control newly on. A blocked action counts as a miss. The check covers the observed controls and end states. It cannot rule out transient changes between readings. The **action plus reply** score additionally requires a completed, accurate acknowledgment. Replies were reviewed against the logged app states. False claims, denials and omitted steps count against this score.

Time starts at text submission or the end of the recorded utterance. Correct state is the first observed change on a trial that ultimately passed. Correct reply ends when the model finished generating the acknowledgment. Times include live provider, controller and app work after input. They exclude initial connection, fixture setup, speaking the command and physical speaker playback. First capture is timed from the start of the capture operation. Matched times use only commands with both measurements and require success in both builds for state or reply latency. Percentiles use nearest rank.

The [previous follow-up](bench-accuracy.md) is a historical reference. It predates the additional failed-lookup guard described there. The earlier first combined build had already reached 98/100 strict in a different run. Load, provider variability and differences in run order can affect these comparisons. One run cannot establish how much any single code change contributed.

## Audit

The [per-command log](strict-click-trials.csv) includes input, expected and actual presses, observed states, tool results, replies, timings and both scores. To check it offline, run the following from the repository root.

```sh
python3 scripts/report_strict_clicks.py
```

The script compares the original 100 rows with the follow-up in [the prior log](accuracy-trials.csv), checks cohort sizes, IDs, unique prompts and input mix, and recalculates strict scores from the saved observations. The acknowledgment judgments are recorded in the CSV. This command does not call providers or operate any apps.
