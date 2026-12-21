# Try the two desktop apps on a Mac

Jarvis has two desktop apps in progress. Both replace the Chrome page, both start the brain by
themselves, and **neither has run on a real Mac yet**. This page is the hand-over for the first launch.
It is written so that you can give it to a coding assistant on your Mac: "Read TRY-DESKTOP-APPS.md and
follow it."

| App | Branch | Folder | Built with | Platforms |
|---|---|---|---|---|
| Native | `claude/macos-app-597943` | `app/` | Swift, SwiftUI, AppKit | macOS only |
| Tauri | `claude/tauri-app-b4baf7` | `desktop/` | Rust core, HTML window | macOS now; Windows and Linux later |

Both branches pass their tests on GitHub Actions (native: 110 tests; Tauri: 98 on macOS, 94 on Linux
and Windows). Those tests cover logic only. Audio, echo cancellation, window sharing, the camera,
permissions and the Keychain are untested.

## Rules for the assistant

1. **Keys are the user's job.** Never ask for, type, print or store an API key. The user pastes each
   key into the app's Keys panel. Do not put a key in a file, a command or an environment variable.
2. **Permission prompts are the user's job.** macOS will ask for the microphone, the camera, the
   Keychain and, for control jobs, Screen Recording and Accessibility. Tell the user what will appear
   and wait. Do not change privacy settings yourself.
3. **Ask before installing anything** (Rust and the Tauri command-line tool in part B). Use the exact,
   pinned versions shown here.
4. **One app at a time.** Both apps and the Chrome page share one state folder; a second brain refuses
   to start. Quit one app before opening the other.
5. **Start with the `fake` backend.** It needs no account and costs nothing. Switch to the real voice
   only after the fake run works.
6. **Do not fix the apps during the test.** Write down what fails, with the exact message and the log
   lines, and go on with the next check. The goal is a comparison.
7. Do not delete the state folder, and stop only processes that these steps started.

## 0. Prepare (once)

Needs: macOS 14 or newer, Python 3.12 or newer, the Command Line Tools (`xcode-select --install`).

Each app lives on its own branch, so give each one its own folder next to the clone. Run this in the
Jarvis clone:

```bash
git fetch origin
```

```bash
git worktree add ../Jarvis-native origin/claude/macos-app-597943
```

```bash
git worktree add ../Jarvis-tauri origin/claude/tauri-app-b4baf7
```

Each folder needs its own Python environment (pinned versions), because the app runs the brain from
`.venv` in its own folder. Do this in `../Jarvis-native` and again in `../Jarvis-tauri`:

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements.txt
```

## A. Native app (Swift)

In `../Jarvis-native`:

1. Test and build. The script writes `app/build/Jarvis.app` and records this folder in it.

   ```bash
   swift test --package-path app
   ```

   ```bash
   app/scripts/build-app.sh
   ```

2. Choose the fake backend and open the app.

   ```bash
   defaults write dev.jarvis.app JarvisBackend fake
   ```

   ```bash
   open app/build/Jarvis.app
   ```

3. Go through the table **"First launch: check in this order"** in `README.md`, section
   "Mac app (native)", steps 1 to 8, with the user. Record each result in the table at the end of
   this page.

4. Real voice: the user saves the OpenAI key (voice) and the Anthropic key (zoom and jobs) in
   **Jarvis > Settings > Keys**. Then:

   ```bash
   defaults delete dev.jarvis.app JarvisBackend
   ```

   Quit and reopen the app, then do step 9 of that table.

Logs: Console.app, subsystem `dev.jarvis.app`. Quit the app before part B.

## B. Tauri app

In `../Jarvis-tauri`:

1. Tools, after the user agrees: Rust (the toolchain version comes from `desktop/rust-toolchain.toml`)
   and the Tauri command-line tool, pinned. The exact commands are in `README.md`, section
   "Desktop app (macOS)", step 1. The first build downloads and compiles the dependencies and takes
   several minutes.

2. Test and build. The app is `desktop/target/release/bundle/macos/Jarvis.app`.

   ```bash
   (cd desktop && cargo test --workspace)
   ```

   ```bash
   (cd desktop/app && cargo tauri build --bundles app)
   ```

3. Choose the fake backend: create
   `~/Library/Application Support/app.jarvis.desktop/brain.json` with this content.

   ```json
   { "args": ["--backend", "fake"] }
   ```

4. Open the app and go through **"First launch: what to check"** in `desktop/README.md` with the
   user. With the fake backend, skip the checks that need an answer from a real model (step 7).

   ```bash
   open desktop/target/release/bundle/macos/Jarvis.app
   ```

5. Real voice: the user saves the keys in the app's **Keys** panel. Remove `brain.json` (or its
   `--backend` option), click **Restart brain**, and run the whole table.

Logs: `~/Library/Logs/app.jarvis.desktop/brain.log`.

## What to compare

Use the same room, the same speakers (not headphones, so that echo cancellation is really tested)
and the same sentences for both apps. Fill in one row per check.

| Check | Native | Tauri |
|---|---|---|
| Builds and tests pass on this Mac | | |
| Opens; the brain starts (seconds until "off") | | |
| Start: microphone prompt, then "listening" | | |
| Echo: with speakers on, Jarvis does not hear itself | | |
| Talking over Jarvis stops it at once | | |
| STOP, Resume, the global STOP shortcut | | |
| Share window: picker shows single windows only | | |
| Zoom: reads small text in the shared window (real voice only) | | |
| Camera: prompt, then preview | | |
| Quit: the brain stops too (`pgrep -f "jarvis serve"` prints nothing) | | |
| Memory and CPU while idle and while talking (Activity Monitor) | | |
| App size on disk | | |
| Anything that felt slow, wrong or ugly | | |

At the end, give the user this table filled in, the exact text of every error, and one sentence on
which app worked better and why.

## If something goes wrong

| Symptom | What to do |
|---|---|
| "The state folder is in use" or the brain does not start | Another Jarvis runs. Quit the other app or the terminal brain. If an app crashed, its brain may be left over: `pkill -f "jarvis serve"`, then Restart brain |
| A permission is on but does not work | The app is signed ad hoc, and macOS ties permissions to that signature, which changes with every build. The user removes Jarvis from that list in System Settings > Privacy & Security and opens it again |
| macOS asks about the Keychain after a rebuild | Expected for an ad-hoc signature. The user chooses Always Allow |
| Jarvis hears its own voice | Echo cancellation failed. Note the microphone and the speakers in use. This is one of the main things to report |
| `swift test` or `cargo` fails | Copy the first error with its file and line. Do not patch the source |
