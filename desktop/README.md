# Jarvis desktop (Tauri)

A desktop client for the Jarvis brain: one window and a tray item. It starts the brain itself, connects
to it, and does what the Chrome page does, without a terminal or a URL.

> **Status: compiled and tested in CI, not yet run on a real Mac.** The pure logic is covered by tests
> that pass on macOS, Linux and Windows in CI, and the app is bundled on macOS. Everything that needs a
> microphone, a screen, a camera or a macOS permission has never run: see
> [First launch](#first-launch-what-to-check).

## Measured

From the CI runs of the `desktop` workflow (GitHub's macOS 15 runner, release build):

| What | Value |
|---|---|
| `Jarvis.app` on disk | 5.1 MB |
| The app's binary | 5.3 MB |
| Tests | 98 on macOS, 94 on Linux and Windows, all passing; 3 more against the real brain (fake backend) on macOS and Linux |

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

The tests against the real brain need the repository's `.venv`:

```bash
cargo test -p jarvis-core --test real_brain -- --ignored --test-threads=1
```

## First launch: what to check

| # | Check | What should happen | If not |
|---|---|---|---|
| 1 | Open `Jarvis.app` | The badge goes from "starting the brain" to "off" within a few seconds | The red box shows the brain's last lines; `brain.log` is in `~/Library/Logs/app.jarvis.desktop/` |
| 2 | Keys panel | OpenAI and Anthropic show "saved" or "from the environment" | Paste the key, Save, then Restart brain. macOS may ask once for Keychain access: Always Allow |
| 3 | Click Start | macOS asks for the microphone (first time), then "listening" | A refusal shows how to turn it on in System Settings |
| 4 | Say hello, then talk over Jarvis | An answer by voice; it stops at once when you talk | Echo: Jarvis hears itself. Report it with your speaker and microphone |
| 5 | STOP, Esc twice, Control+Option+Esc | Silence until Resume | If the shortcut is taken, a notice says so |
| 6 | Share window | The system picker lists windows only, never Jarvis itself or a whole screen | If macOS asks for Screen Recording, note it: to verify |
| 7 | Ask about small text in the shared window | "Looking closely...", then the exact text | |
| 8 | Camera | macOS asks for the camera; a preview appears in the side panel | |
| 9 | Close the window | Jarvis stays in the menu bar; the tray menu has STOP and Quit | |
| 10 | Quit | The brain stops too (no `python -m jarvis` left in Activity Monitor) | |

**Signature and permissions (to verify on your Mac).** A locally built app is signed ad hoc. macOS
ties the microphone, camera and Keychain permissions to that signature, so after every rebuild it may
ask again. The brain is a child of the app, and macOS normally attributes a child's screen and input
access to the app that started it: for control jobs, grant Screen Recording (and Accessibility for
drive mode) to **Jarvis**, not to Python or the terminal.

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
