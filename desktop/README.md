# Jarvis desktop (Tauri)

A desktop client for the Jarvis brain: one window and a tray item. It starts the brain itself, connects
to it, and does what the Chrome page does, without a terminal or a URL.

> **Status: compiled and tested in CI with the brain it runs; the first version ran once on a Mac.** The pure logic is covered
> by tests that pass on macOS, Linux and Windows in CI, and the app is bundled on macOS. The echo
> choice, gain control setting, echo probe, Interrupt, control choice and Jarvis's own cursor have not
> run on a real Mac yet: see [Not yet run on a Mac](#not-yet-run-on-a-mac) and
> [First launch](#first-launch-what-to-check).

## Measured

From the CI runs of the `desktop` workflow (GitHub's macOS 15 runner, release build):

| What | Value |
|---|---|
| `Jarvis.app` on disk | 5.3 MB |
| The app's binary | 5.5 MB |
| Tests | 121 on macOS, 117 on Linux and Windows, all passing; 3 more against the real brain (fake backend) on macOS and Linux |

Start-up time and memory need the app running on a Mac and are not measured yet.

## How it is built

```mermaid
flowchart LR
  subgraph app["Jarvis.app"]
    ui["Window (web view)<br/>draws the view, sends actions"]
    core["Rust core<br/>state model · link · voice · capture"]
    os["macOS parts<br/>voice unit · ScreenCaptureKit · AVFoundation · Keychain"]
    ui -- "4 commands" --> core
    core -- "view event" --> ui
    core --> os
  end
  core -- "child process" --> brain["Brain (Python)"]
  core <-- "WebSocket on 127.0.0.1" --> brain
```

| Part | Where | What it does |
|---|---|---|
| `crates/protocol` | Rust | Every message and the binary frame codec of `protocol/jarvis.v1.json`. Tested against the schema's examples and the brain's frame fixtures |
| `crates/core` | Rust, no hardware | The brain process, the WebSocket link, the voice path (resampling, playback accounting), the send scheduler, image pacing and encoding, key rules, and the state model (the logic of `web/app.js`) |
| `app/src/platform` | Rust, one module per OS | Voice input and output with echo cancellation, the shared window, the camera, the key store |
| `app/src/runtime.rs` | Rust | The one task that owns all of it and carries out the state model's effects |
| `ui/` | HTML, CSS, JavaScript modules | Draws the view; no framework, no build step, no npm |

Audio and images never cross the web view. The web view can call four commands (`act`, `ready`,
`save_key`, `remove_key`) and listen to two events; its Content-Security-Policy allows only the app's
own files.

## Decisions

**Echo cancellation: the system's voice-processing unit on macOS.** The microphone and the voice
playback both go through one `kAudioUnitSubType_VoiceProcessingIO` unit, so Apple's echo canceller
gets the exact signal that reaches the speaker as its reference. A WebRTC audio-processing library
would need that reference copied in by hand with the right delay, and it pulls in a C++ build. The
cost: the unit follows the default devices chosen when it opened, and it lowers other apps' audio
while it runs (the app asks for the smallest ducking). On Windows the matching part is the system's
voice capture DSP; on Linux PipeWire's echo-cancel module. Neither is built yet.

**Echo: the brain decides, the app does not gate the microphone.** The voice unit cancels most of the
echo, but with speakers close to the microphone some of Jarvis's voice comes back loud enough for the
provider's turn detection to take it for the user. The brain knows exactly what it sent for playback,
so it compares each microphone frame with that (`--echo-guard auto`). The app only sends the
echo-cancelled microphone. How the guard works, how loud a voice must be to get through, and how to
read its log line: [Loudspeakers: Jarvis hearing itself](../README.md#loudspeakers-jarvis-hearing-itself).

**Honest playback reports.** The guard counts Jarvis as speaking until the app says a reply was played
or cut. Every playback report carries the output delay (`latency_ms`: the speaker path delay plus the
buffer the audio unit holds, in whole milliseconds), so the guard also covers the voice still on its
way to the speaker. Every reply that got `audio.begin` ends with a report: `done` when it played out,
`flushed` with what was heard when it was cut, also when End session or a failed microphone switch
drops it. A microphone switch keeps the voice in the player and plays on once the new microphone runs.

**Gain control off.** The voice unit's automatic gain control raises what is left of the echo together
with a quiet voice, and its level wanders, which makes the echo harder to tell from the user. The app
turns it off before the unit is prepared, reads the setting back, and says so in the transcript if
macOS changed it. Whether this helps on a given Mac is what the echo probe measures.

**Origin.** The brain accepts a socket only when `Origin` equals `http://` + `Host`, which stops other
web pages in a browser. The app is not a browser: it sends `Host: 127.0.0.1:PORT` and
`Origin: http://127.0.0.1:PORT` and proves itself with the token, like the page. No brain change.

**The brain as a child.** The app runs `.venv/bin/python -m jarvis serve --port 0` without a shell,
reads the port and token from the line the brain prints, reads both output pipes so they never fill
(the last 40 lines are shown if it dies, everything goes to `brain.log` in the app's log folder),
restarts it up to 3 times in 5 minutes, and on quit sends SIGTERM to that child only, then kills it
after 5 s.

**Keys.** One entry per provider in the Keys panel. A key goes from the entry field to the Keychain
once and reaches the brain only as an environment variable of the child process (`OPENAI_API_KEY`,
`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY`). No command returns it,
nothing logs it, it is never in a file, a command line or the WebSocket. A key in the environment the
app was started from still works and shows as "from the environment".

**Settings.** `brain.json` in the app's configuration folder
(`~/Library/Application Support/app.jarvis.desktop/` on macOS) may set the repository and the brain's
options until the settings screen exists:

```json
{ "repo": "/path/to/Jarvis", "args": ["--write-root", "/path/to/project"] }
```

## Dependencies

Every version is pinned with `=`; each was published at least seven days before it was chosen.

| Crate | Version | Why |
|---|---|---|
| tauri, tauri-build | 2.13.1, 2.8.1 | The window, the tray, the command and event bridge |
| tauri-plugin-global-shortcut | 2.4.1 | STOP from anywhere (Control+Option+Esc) |
| tokio | 1.54.2 | The core's tasks, the child process, timers |
| tokio-tungstenite, futures-util | 0.30.0, 0.3.34 | The WebSocket client to the brain (no TLS: loopback only) |
| serde, serde_json | 1.0.230, 1.0.157 | The protocol's JSON |
| jpeg-encoder, png | 0.7.1, 0.18.1 | Frame and snapshot encoding, pure Rust |
| rtrb | 0.4.1 | Lock-free ring from the audio thread to the core |
| libc | 0.2.191 | SIGTERM to the brain child (Unix) |
| coreaudio-rs | 0.14.2 | The voice-processing audio unit (macOS) |
| objc2 and its framework crates, block2, dispatch2 | 0.6.5, 0.3.2, 0.6.2, 0.3.1 | ScreenCaptureKit, AVFoundation, the microphone permission (macOS) |
| security-framework | 3.7.0 | The Keychain (macOS); smaller than the `keyring` crate, which wraps it |

## Build

On a Mac with Xcode's command-line tools, Rust and the Tauri command-line tool:

```bash
cd desktop/app
```

```bash
cargo tauri build --bundles app
```

The app is `desktop/target/release/bundle/macos/Jarvis.app`. Tests:

```bash
cd desktop
```

```bash
cargo test --workspace
```

The window's own choices are one word each in files next to `brain.json`: `microphone.txt` (a device
UID), `echo.txt` (`auto`, `half-duplex` or `off`), `control.txt` (`off`, `background` or `drive`; an
older `drive-mode.txt` with `on` becomes `drive`) and `voice-agc.txt` (`on` turns gain control back on,
read at each Start). `--echo-guard` or any control option in `brain.json` (`--allow-control`,
`--no-control`, `--control-mode`, `--control-approval`) wins over the window's choice.

The tests against the real brain need the repository's `.venv`:

```bash
cargo test -p jarvis-core --test real_brain -- --ignored --test-threads=1
```

## Echo, Interrupt and the mouse and keyboard

**Sound** (next to the microphone menu). Changing it restarts the brain, so, like the mouse-and-keyboard
choice, it is locked while a mouse-and-keyboard job waits or runs.

| Choice | Brain option | Use it when |
|---|---|---|
| Speakers (Jarvis ignores its own echo) | `--echo-guard auto` (default) | Laptop or desk speakers: the brain lets the microphone through only when it is clearly louder than the echo of what Jarvis plays, so you can still talk over Jarvis, though it may need a loud voice |
| Speakers, no talking over Jarvis | `--echo-guard half-duplex` | Speakers and Jarvis still interrupts itself: it does not listen while it speaks; stop it with Interrupt or Space |
| Headset | `--echo-guard off` | Headphones or a headset: nothing comes back, nothing is filtered |

**Interrupt.** While Jarvis speaks, an Interrupt button shows in the top bar; Space in the window does
the same, unless a text field or a button has the focus, and not while a mouse-and-keyboard job waits or
runs (the keys Jarvis types could land in the window). It stops the reply, like talking over Jarvis, and
nothing else. Esc twice within a second is still STOP. The app silences the voice at once and the brain ends the reply. There is no system-wide
shortcut for Interrupt.

**Echo probe.** One command measures how much echo comes back on your Mac. Close other apps that play
sound, set the volume as you use it, stay quiet for about 25 seconds:

```bash
desktop/target/release/bundle/macos/Jarvis.app/Contents/MacOS/jarvis --echo-probe EMEET
```

The last word picks the microphone by part of its name (leave it out for the system default). macOS
asks for microphone access for the terminal the first time. The probe plays a noise four times and
prints one row per setting:

| Column | Meaning |
|---|---|
| voice processing | `bypassed`: the raw echo; `on`: what the brain gets after Apple's echo canceller |
| AGC | automatic gain control off (the app's setting) or on |
| room | the microphone with nothing playing |
| echo | the microphone while the noise plays at -20 dBFS and nobody talks |
| echo - room | how far the leftover echo is above the room: near 0 dB, the canceller removes it all |
| delay | from playing to hearing the noise, found by cross-correlation; `-` when the noise is not found (`match` below 0.10) |
| match | how clearly the noise was found in the recording, 0 to 1 |

How to read it: the `on` rows should be far below the `bypassed` rows. If `on, AGC on` is louder than
`on, AGC off`, keep gain control off. Speech while Jarvis talks must be clearly louder than the `on`
echo level for "Speakers (Jarvis ignores its own echo)" to let it through; if it is not, use "Speakers,
no talking over Jarvis" or a headset.

**The echo guard's log line.** Each time Jarvis stops speaking, the brain writes one line starting with
`echo guard:` to `~/Library/Logs/app.jarvis.desktop/brain.log`: how many microphone frames it held
back, the echo level it learned, the loudest held and passed frames, and how loud a voice must be now
to get through. To see the latest:

```bash
grep "echo guard" ~/Library/Logs/app.jarvis.desktop/brain.log | tail -5
```

**Mouse and keyboard.** Changing it restarts the brain, so it is locked while a mouse-and-keyboard job
waits or runs.

| Choice | Brain options | What happens |
|---|---|---|
| Off (default) | `--no-control` | Jarvis only reads, whatever the brain's own settings say |
| In the background | `--allow-control --control-mode background --control-approval session` | Jarvis works in one app with its own cursor; your mouse and keyboard stay yours. The card offers "Allow once" and "Allow for this session"; the second is listed under "Allowed without asking" with Take back. The job ends if you bring another app to the front |
| With my mouse | `--allow-control --control-mode drive` | Jarvis moves your real pointer and types. Every job asks; moving the mouse stops it |

**Jarvis's own cursor.** During a control job, an orange dot with the brain's label ("click at 512,
300") shows where Jarvis acts, and in the background an orange line outlines the app's window. They are
native panels that never take the focus, let clicks through and are left out of screen captures, so the
app in front stays in front and the brain's screenshots do not show them. They disappear when the job
ends, at STOP, and when the connection drops. Linux and Windows show a note instead.

**Permissions.** Both control choices need Screen Recording and Accessibility for **Jarvis** in System
Settings > Privacy & Security; the brain checks them before a job starts.

## Not yet run on a Mac

- Whether gain control off lowers the leftover echo, and the probe itself.
- The three Sound choices with the brain's echo guard, and Interrupt.
- "Allow for this session", the approvals list and Take back.
- The cursor panels: that they never take the focus, follow the point on a second display, and are
  left out of the brain's screenshots (newer macOS versions may ignore that setting for some capture
  methods).
- Whether macOS attributes the brain's Screen Recording and Accessibility to Jarvis.

## First launch: what to check

| # | Check | What should happen | If not |
|---|---|---|---|
| 1 | Open `Jarvis.app` | The badge goes from "starting the brain" to "off" within a few seconds | The red box shows the brain's last lines; `brain.log` is in `~/Library/Logs/app.jarvis.desktop/` |
| 2 | Keys panel | OpenAI and Anthropic show "saved" or "from the environment" | Paste the key, Save, then Restart brain. macOS may ask once for Keychain access: Always Allow |
| 3 | Click Start | macOS asks for the microphone (first time), then "listening" | A refusal shows how to turn it on in System Settings |
| 4 | Sound "Speakers (Jarvis ignores its own echo)", no headset: say hello, let Jarvis answer to the end, then talk over a long answer | Answers are not "(interrupted)" unless you spoke; talking over it stops it | Run the echo probe and keep its table; try "Speakers, no talking over Jarvis" |
| 5 | While Jarvis speaks: Interrupt, then Space (click the conversation first so no field has the focus) | The reply stops each time; Jarvis keeps listening | |
| 6 | STOP, Esc twice, Control+Option+Esc | Silence until Resume | If the shortcut is taken, a notice says so |
| 7 | Share window | The system picker lists windows only, never Jarvis itself or a whole screen | If macOS asks for Screen Recording, note it: to verify |
| 8 | Ask about small text in the shared window | "Looking closely...", then the exact text | |
| 9 | Camera | macOS asks for the camera; a preview appears in the side panel | |
| 10 | Close the window | Jarvis stays in the menu bar; the tray menu has STOP and Quit | |
| 11 | Mouse and keyboard: In the background. Ask "add milk to my shopping list in Notes" with Notes open behind another app | A card names Notes with "Allow once" and "Allow for this session"; the job panel says "in Notes"; an orange dot with a label moves inside an orange outline of Notes; your own pointer does not move and the app in front stays in front | Note which part differs. If Jarvis's window or the panels come to the front, the job ends: report it |
| 12 | After "Allow for this session": ask a second Notes task, then Take back | The second job starts without a card; after Take back the next one asks again | |
| 13 | Mouse and keyboard: With my mouse. Ask to open Calendar | Every job asks; your pointer moves with the orange dot on it; moving the mouse stops the job | |
| 14 | Mouse and keyboard: Off. Ask the same | Jarvis says it cannot use the mouse and keyboard | |
| 15 | Quit | The brain stops too (no `python -m jarvis` left in Activity Monitor) | |

**Signature and permissions (to verify on your Mac).** A locally built app is signed ad hoc. macOS
ties the microphone, camera and Keychain permissions to that signature, so after every rebuild it may
ask again. The brain is a child of the app, and macOS normally attributes a child's screen and input
access to the app that started it: for control jobs, grant Screen Recording and Accessibility to
**Jarvis**, not to Python or the terminal.

## Known limits

- The voice unit stays on the audio devices that were the defaults when Start was pressed. After
  plugging in headphones, click End session, then Start. Growing "mic samples dropped" or "speaker gaps"
  in the status line are the sign.
- The shared window's frame size is fixed when sharing starts: after resizing the window a lot, stop
  sharing and share it again.
- If the app is killed (Force Quit), the brain it started keeps running and holds `~/.jarvis`, so the
  next start reports that the state folder is busy. Quit the leftover `python -m jarvis` in Activity
  Monitor. A small brain change (stop when its standard input closes) would remove this.

## Windows and Linux

The core and its tests run on both. Voice, window sharing, the camera and saving keys say "not built
for Windows/Linux yet" and do nothing else: voice without the system's echo cancellation would make
Jarvis hear itself. The brain does not run on Windows yet (it uses Unix signal handlers).
