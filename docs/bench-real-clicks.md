# Real clicks in Calculator and TextEdit

The [follow-up benchmark](bench-verified-clicks.md) compares the next set of changes in background mode.

On December 26, 2026 (UTC), the updated Jarvis hit all eight targets in fresh conversations. Only two commands finished with one click request and a correct spoken acknowledgment. On six commands, the model requested another click after the app had already changed. A test guard blocked those requests. The model then incorrectly told the user the click had failed.

[Trial data, coordinates and model replies](real-click-trials.csv) · [Separate local timing tests](bench-live-clicks.md)

## Matched trials

Each version received the same eight commands, half typed and half spoken. Each target was tested once per version. The baseline was `6803b149`. The update was the local working tree with revised element matching, asynchronous image delivery and ScreenCaptureKit capture.

| Measure | Baseline | Updated |
|---|---:|---:|
| Correct first click with verified app change | 2/8 | 8/8 |
| Wrong physical click | 1/8 | 0/8 |
| First click blocked outside permitted controls | 5/8 | 0/8 |
| Commands with extra requests after a physical click | 1/8 | 6/8 |
| One request, verified change and correct acknowledgment | 2/8 | 2/8 |
| Median window capture | 144 ms (11 captures) | 86 ms (17 captures) |
| Median time to first click request | 1.10 s | 0.99 s |
| Median time to verified change on the two shared hits | 2.21 s | 1.58 s |
| Median time to first reply audio after a tool result, all commands | 2.91 s | 4.35 s |
| Median time to finish generating the reply, all commands | 4.99 s | 5.88 s |

Capture took 40% less time. The only targets both versions hit were Calculator 7 and 4. Their median time to a verified change fell by 629 ms (28%). The median time to finish a reply across **all** commands rose by 895 ms (18%). This includes quick refusals, blocked repeats and failure explanations. The small sample and different failure paths prevent a general speedup claim.

### Updated timing by command

Times are seconds from text submission or the end of the spoken request. “Changed” is the first observed change in the app. “Finished” is the end of model generation. A blocked request never posts another mouse event.

| App | Target | Input | Mouse up | Changed | Finished | Extra requests blocked |
|---|---|---|---:|---:|---:|---:|
| Calculator | 7 | Text | 1.451 | 1.482 | 2.851 | 0 |
| Calculator | 4 | Speech | 1.638 | 1.674 | 4.098 | 1 |
| Calculator | 2 | Text | 1.477 | 1.507 | 6.120 | 2 |
| Calculator | 8 | Speech | 1.805 | 1.840 | 3.687 | 0 |
| TextEdit | Bold | Text | 3.359 | 3.400 | 6.400 | 1 |
| TextEdit | Italic | Speech | 3.131 | 3.171 | 6.415 | 1 |
| TextEdit | Underline | Text | 2.806 | 2.848 | 5.646 | 1 |
| TextEdit | Strikethrough | Speech | 3.819 | 3.858 | 6.745 | 1 |

The median change took **2.34 s** overall, **2.18 s** for typed commands and **2.51 s** after speech. Calculator used accessibility elements for all four first clicks (median 1.59 s). TextEdit used the vision pointer for all four (median 3.29 s). App and targeting method vary together, so these timings cannot isolate the cost of vision.

## What went wrong

* On the baseline, the model supplied both element 2 and the label “2 button”. Element 2 was All Clear. The click executed and the display stayed at zero. The baseline also aimed at the same JPEG point (92, 23) for all four TextEdit controls. The guard blocked it each time. For Calculator 8, the model asked for the Calculator icon and the guard blocked the resulting point.
* On the update, the first tool result succeeded on all eight commands. Seven more requests followed across six commands, aimed at the same controls. Every requested repeat came after the observed change. Retrying a toggle can undo it, and retrying a digit can enter it twice. The guard returned an error, which affected the final replies. This test cannot tell us how an unrestricted session would have ended.
* The next experiment should check the observed app state before allowing another click for the same one-click instruction. If the requested state is already present, return that success to the model. Track both extra requests and correct acknowledgments.

## Continuous conversation pilot

In a separate updated run with conversation history retained within each app, **5/8** commands produced the requested change. Two triggered blocked repeats, and one recovered after a stale first request. Two later prompts produced no click request after the model reported losing control. The final command encountered a capture failure during a desktop switch. This pilot used a different task mix and is excluded from the matched results.

## Method and limits

* One Mac running macOS 26.5.2 and Python 3.12. The models were `gpt-realtime-2.1-mini` for conversation and tool calls, `gpt-6-luna` for decisions and `claude-haiku-5-5` for visual pointing when needed.
* Each matched command started in a fresh, connected Jarvis session with a warm window capture. The version going first alternated within each app. Calculator started at zero and the requested TextEdit toggle started off in a disposable document. Setup, resets and a focus interruption before a prompt were excluded.
* The prompt was “In [app], click the [control] button once.” Speech used macOS-generated audio streamed at real time in 20 ms chunks at 24 kHz with trailing silence trimmed. An in-process client drove the Jarvis session, tool loop and real macOS mouse driver. Timing excludes microphone hardware, client transport, connection setup and speaker playback.
* The temporary harness exposed only the click tool. It captured only the test window, checked the foreground app and window, and allowed one physical left click per command on a permitted group of controls. It did not supply the expected coordinates. The guard could block an off-target action or an extra click. Its checks and app-state polling add overhead.
* A hit required a mouse event on the correct accessibility control and the expected display value or toolbar toggle. For Strikethrough, the final position-based check returned no controls. The initial change and a separate direct accessibility read of the same document both confirmed it was on.
* In the CSV, coordinates are proposed JPEG pixels in attempt order, including rejected attempts. The first click path records the initial resolution attempt, which can fail before dispatch. Capture and decision columns list individual durations. Blank timings indicate missing events or unavailable instrumentation. The continuous pilot had less timing instrumentation and one missing reply.
