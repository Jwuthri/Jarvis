# Live click performance on macOS

For real mouse events and live model calls, see the [Calculator and TextEdit benchmark](bench-real-clicks.md).

Compared the same benchmark script against commit `6803b149` and the updated Python brain on one Apple Silicon Mac running macOS 26.5.2 and Python 3.12. The script records intended clicks in memory and never posts input events. No remote model or microphone was used.

## Measured on this Mac

| Test | Before median | After median | Before p95 | After p95 |
|---|---:|---:|---:|---:|
| AppKit tool call to result, 25 attempts | 144.5 ms | 96.9 ms | 156.4 ms | 99.7 ms |
| Main display JPEG, 25 warm captures | 203.1 ms | 89.1 ms | 224.2 ms | 98.3 ms |
| Single window JPEG, 25 warm captures | 142.7 ms | 80.7 ms | 160.1 ms | 92.2 ms |

**Target selection.** Five requests ran five times each against a separate AppKit process. The window contained Save As, Save, Help, three Edit buttons, a disabled button and a changing counter. The script used real window captures, macOS Accessibility reads and hit tests, and the offline heuristic. It checked the planned coordinates against the known button rectangles. The baseline hit 15 of 25 targets. The update hit 25 of 25 and excluded the disabled control. A second run of the updated code also hit 25 of 25 with an 88.1 ms median. These cases exercise label and position ambiguity. They do not establish accuracy on arbitrary applications.

The timed portion starts with a live click tool request and includes the local result and post-action screenshot. The test uses the integration suite's recording driver for input, zero minimum action interval, an already open job and immediate fake voice delivery. Real input dispatch, UI reactions, speech, approval time, network calls and provider inference can add latency.

**Capture alignment.** The display JPEG was 1280 × 720 and the test window JPEG was 1280 × 782. Both implementations passed 130 of 130 window checks, including warm-up. Each check sampled a dark marker and the adjacent light background and verified the round trip between screen points and JPEG pixels. First display capture in a fresh process took 215.2 ms before and 290.5 ms after, including lazy framework imports. Warm capture times exclude this first sample. First window samples were 173.8 ms and 162.7 ms with AppKit already loaded.

## Controlled timings with simulated delays

| Test | Before | After |
|---|---:|---:|
| Mean tool time, 100 scripted targets | 93.2 ms | 16.5 ms |
| Target decisions in those 100 steps | 60 | 10 |
| Median tool time, six steps with a 0.5 fps image limit | 2,001.0 ms | 153.6 ms |
| Median tool time, six steps with a 1 fps image limit | 1,001.0 ms | 154.4 ms |

The ranking test repeats ten cases ten times. It supplies correct tie decisions after 150 ms and disables input pacing to isolate targeting. Both versions hit 100 of 100. With the real offline heuristic instead of scripted answers, one pass hit 6 of 10 before and 10 of 10 after. One unqualified Edit request uses the first matching control as its expected answer.

The rate-limit tests use a changing fake screen, the usual 150 ms action interval, a 150 ms risk decision and the real RateGate. The updated loop returns local results before image delivery. By the sixth return the baseline had sent seven images and the update had sent one, with the newest view pending. These timings measure tool completion only. The voice still waits for its next allowed image slot when it needs fresh pixels. The timing differences overlap and should not be added together.

## Reproduce

Run from the repo root with the macOS dependencies in `requirements.txt`. The first two commands open temporary test windows. Screen Recording is required for all three capture tests and Accessibility for the button test. The display test reads the main display. Captures are discarded after use.

```sh
export PYTHONPATH=brain:.
.venv/bin/python scripts/bench_live_clicks.py --buttons --rounds 5
.venv/bin/python scripts/bench_live_clicks.py --window --rounds 25
.venv/bin/python scripts/bench_live_clicks.py --capture --rounds 25
.venv/bin/python scripts/bench_live_clicks.py --heuristic --rounds 1
.venv/bin/python scripts/bench_live_clicks.py --rounds 10
.venv/bin/python scripts/bench_live_clicks.py --fps 0.5 --rounds 6
.venv/bin/python scripts/bench_live_clicks.py --fps 1 --rounds 6
```

For the baseline, keep the same script and interpreter. Export the earlier source into a temporary directory and run the same commands with the alternate import path.

```sh
base=$(mktemp -d)
git archive 6803b149 brain tests protocol scripts | tar -x -C "$base"
export PYTHONPATH="$base/brain:$base"
```
