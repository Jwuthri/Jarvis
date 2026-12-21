# Desktop apps: first run on a real Mac, what broke, what we changed

This records the first real run of the two desktop apps (see [TRY-DESKTOP-APPS.md](TRY-DESKTOP-APPS.md)):
what was wrong, what we tried and where the changes are. **None of the audio fixes has been checked
by ear yet.** That's the next step.

Test Mac: Apple silicon, laptop lid closed. Microphone "EMEET SmartCam C960 4K" (USB, 48 kHz).
Speakers "MacBook Pro Speakers" (built-in, 48 kHz). Display "DGVIEW390" (HDMI).

## Where the changes are

| App | Branch | New commits |
|---|---|---|
| Tauri | `claude/tauri-app-b4baf7` | `27b32cb` mic picker, `e02749c` echo guard, `5e9a634` brain echo gate, `90eb2a3` brain step notes, `badfd30` job feed and drive mode |
| Native (Swift) | `claude/macos-app-597943` | `f1a8127` audio start fix, `d7ad3bc` echo gate, `56bfc16` drive-mode setting, `35969bd` brain step notes, `cf499b2` job feed, `116aa7f` brain echo gate |

Both branches carry the same two brain commits (step notes and echo gate), cherry-picked from one
branch to the other.

## Problems

### 1. Swift app: audio never starts

**Symptom.** Start fails at once with `com.apple.coreaudio.avfaudio error -10875`
(`kAudioUnitErr_FailedInitialization`).

**Cause.** `VoiceAudio.build()` turned on voice processing (`setVoiceProcessingEnabled(true)`) before
the engine had an output side, so the engine built a voice unit with no speaker. Reproduced in a
standalone program on the test Mac:

| Variant | Result |
|---|---|
| Original code | fails, -10875 |
| Mono format for the mic connection | fails, -10875 |
| Voice processing also on the output node | fails, -10875 |
| No voice processing | starts |
| Touch `engine.mainMixerNode` first, then voice processing | starts, mic delivers ~48,000 frames/s |

**Fix** (`f1a8127`). Create the mixer before turning on voice processing. A failure in either audio
call is now logged with its step, domain and code (Console, subsystem `dev.jarvis.app`, category
`audio`).

**Not possible: a mic picker in the Swift app.** Setting the device before voice processing is refused
(-10851). Setting it after makes start fail (-10875). A picker would mean replacing `AVAudioEngine` with
Apple's voice-processing unit used directly, as the Tauri app does. The Swift app follows the macOS
default input.

### 2. Tauri app: does not hear the user

**Symptom.** The session starts and the voice connects, but nothing the user says is heard.

**Cause.** The app records from the macOS default input. That was the MacBook's built-in mic, nearly
silent with the lid closed.

**Fix** (`27b32cb`). A **Microphone** menu next to Start: "System default", then each input device.
The choice is saved in `~/Library/Application Support/app.jarvis.desktop/microphone.txt` and applied
again live. A missing device falls back to the default, with a notice.

### 3. Both apps (and Chrome): Jarvis interrupts itself

**Symptom.** With speakers on, almost every reply ends "(interrupted)". `brain.log` shows
`user speech started` while Jarvis is talking. It happens in Tauri, in the Swift app and in the
original Chrome page, so the front end isn't the cause.

**What we found.**
- The echo cancellers work. The Swift app's cut a speaker test tone from 6.5 dB above the noise floor
  to 8 dB below it.
- They don't cancel enough. Speech played at −19.7 dBFS came back in the EMEET at −24 to −32 dBFS
  through Tauri's voice unit. OpenAI's turn detection takes that as the user speaking.
- The setup makes it worse. Sound plays from the closed laptop's speakers, right under the webcam mic.

**What we changed.** Three layers, all with a loudness threshold:

| Layer | Commit | What it does | Setting |
|---|---|---|---|
| Brain (all front ends) | `5e9a634` / `116aa7f` | OpenAI input noise reduction. While a reply plays, mic frames below the threshold become silence; a louder frame opens the gate for 300 ms so a real interruption gets through. One `echo gate:` line per reply in `brain.log` | `--noise-reduction far_field` (default), `--echo-gate-dbfs -30` (default; `-120` = off), `--vad-threshold 0..1` |
| Tauri app | `e02749c` | Mutes residual echo on the device, before it is sent | in code |
| Swift app | `d7ad3bc` | Same idea at −32 dBFS | `defaults write dev.jarvis.app echoGateDb -32` |

**Tuning.**
- Read the `echo gate:` lines in `~/Library/Logs/app.jarvis.desktop/brain.log` (Tauri) or Console
  (Swift).
- Echo still gets through: raise the threshold, e.g. `-26`.
- You must shout to interrupt Jarvis: lower it, e.g. `-36`.
- In the Swift app the app gate and the brain gate overlap, and the app gate hides frames from the
  brain's log line. To tune only the brain gate, set the app gate out of the way:
  `defaults write dev.jarvis.app echoGateDb -60`.

**Not verified.** Whether Jarvis still interrupts itself in a real conversation, and whether
interrupting it on purpose still works. A quick check: with headphones the problem should be gone.
Setting the output to the HDMI display should help too.

### 4. You can't see what a job does

**Symptom.** "Check my calendar" ran as a background read job. All you saw was a terse step list, and
the job failed: a read job can only read files, and Calendar data isn't readable as plain files.

**What we changed.**
- **Step notes** (`35969bd` / `90eb2a3`, brain). Each note ends with what the step found, as counts
  only: `search 'port' in . → 3 matches`, `read x.py lines 1-400 → 42 lines`, `run: make test → exit 0`.
  Length cap, secret masking and path policy are unchanged.
- **Live job feed** (`cf499b2` Swift, `badfd30` Tauri). The job panel keeps every step, scrolls to the
  newest, counts elapsed time (m:ss) and stays after the job until the next one or Dismiss. A
  mouse-and-keyboard job never brings the Jarvis window to the front.
- **Drive mode setting** (`56bfc16` Swift, `badfd30` Tauri). "Let Jarvis use the mouse and keyboard",
  off by default. When it's on, the brain starts with `--allow-control --control-mode drive`, so a task
  like "open my calendar" can really open Calendar where you can see it. You still click Allow for each
  job. Grant **Jarvis** Screen Recording and Accessibility in System Settings → Privacy & Security.

**Not verified.** How the panel looks during a real job, and drive mode driving a real app.

## Other findings

| Finding | Where |
|---|---|
| 5 tests in `tests/integration/test_sandbox_macos.py` fail when Xcode.app (not the Command Line Tools) is the selected developer folder. `/usr/bin/git`, `make` and `python3` are xcrun shims that need `Xcode.app/Contents/Info.plist` and frameworks outside `Contents/Developer`, which the sandbox doesn't allow. Write jobs can't run those tools on such a Mac. Workaround: `sudo xcode-select -s /Library/Developer/CommandLineTools`. Not fixed | `brain/jarvis/worker/sandbox.py` `read_trees()` |
| `node --test web/tests/` (README and Makefile) fails on Node 22. Use `node --test web/tests/*.test.mjs`. Not fixed | `Makefile`, `README.md` |
| An Anthropic key that is wrong only shows up when a job runs, as "the worker model returned an error (401)" | worker |

## Results so far

| Check | Native | Tauri |
|---|---|---|
| Builds, tests pass | yes (114 Swift, 1,407 Python; 5 known sandbox failures) | yes (104 Rust, 1,408 Python; 5 known sandbox failures) |
| Brain starts | yes | yes |
| Hears the user | not yet confirmed after the fix | yes, with the mic picker |
| Echo / talks over itself | bad before the fix; not re-checked | bad before the fix; not re-checked |
| Mic picker | not possible with AVAudioEngine | yes |
| App size | 2.3 MB | 5.1 MB |
