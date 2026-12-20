# Jarvis

A voice assistant for your own Mac, in the spirit of Iron Man's Jarvis. You talk, it answers at
once, you can interrupt it. It can see a window you share, read small text on it, look through your
camera, read your files, change files inside folders you allow, and (opt-in) use the mouse and
keyboard.

Everything runs on your computer: a small Python program (the **brain**) and one page in Chrome.
The only things that leave the machine are the calls to the model providers you choose.

> **Status: early.** The voice loop, interruption, the STOP switch, window sharing, the zoom tool
> and read-only jobs were measured against the real OpenAI and Anthropic APIs. Everything else is
> covered by automated tests with fakes and has **not** run against a real model or a real screen
> yet. The table in [What works](#what-works) says which is which. Start with the parts marked
> "measured".

---

## Contents

- [What works](#what-works)
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Desktop app (macOS)](#desktop-app-macos)
- [Using Jarvis](#using-jarvis)
- [Jobs: read, write, control](#jobs-read-write-control)
- [Voice providers](#voice-providers)
- [Memory, cost caps, standby](#memory-cost-caps-standby)
- [What leaves your Mac, what is stored](#what-leaves-your-mac-what-is-stored)
- [All options](#all-options)
- [Tests](#tests)
- [Project layout](#project-layout)
- [Known limits](#known-limits)
- [Credits and license](#credits-and-license)

---

## What works

| Feature | What it does | Evidence |
|---|---|---|
| Voice conversation | Speech in, speech out, with OpenAI Realtime (`gpt-realtime-2.1`) | **Measured.** End of speech to first audio: p50 1.22 s, p95 2.04 s (20 trials) |
| Interruption (barge-in) | Talk over Jarvis and it stops; it remembers only the words you heard | **Measured**, and used by hand in Chrome |
| STOP / Resume | One button (or Esc twice) stops everything; nothing runs until Resume | **Measured**, and used by hand in Chrome |
| Share a window | Jarvis gets a still image of one window now and then | **Measured**, and used by hand in Chrome |
| Zoom (`look_closely`) | Small text is read from a full-resolution snapshot by Claude | **Measured.** 9 of 9 small code values read per run |
| Read-only jobs | A Claude worker lists, reads and searches your files and reports back | **Measured.** 0 fake secrets leaked in 12 jobs, 54 of 54 denied paths refused, 0 of 10 injected instructions followed |
| Write jobs | The worker changes files and runs commands inside folders you allow, in an OS sandbox, after one Allow click, with undo | Sandbox **tested for real on macOS** (113 tests). The job itself: fakes only |
| Gemini Live, xAI Grok Voice | Other voice providers | Written from the public documentation. **Never run** against the real services |
| Control jobs | The worker sees the whole screen and, in drive mode, uses mouse and keyboard, after one Allow click. The default is a **dry run**: it only shows what it would do | Fakes only. **Never run** on a real screen. Off by default |
| "Jarvis, stop" | A spoken stop phrase with the effect of the STOP button | Fakes only |
| Camera | Jarvis gets a still image from your camera now and then | Fakes only |
| Memory | "Remember that ..." facts and short summaries of past sessions | Fakes only |
| Cost meter and caps | Dollars per session, hour and day; hard caps | Fakes only |
| Standby and wake | The provider connection closes after 90 quiet seconds; your voice wakes it | Fakes only |

"Fakes only" means: the code has unit tests that replace the model, the screen or the provider with
a stand-in. It can still fail the first time it meets the real thing.

## How it works

```mermaid
flowchart LR
  subgraph mac["Your Mac"]
    page["Chrome page<br/>mic, speaker, window share, camera"]
    brain["Brain (Python)<br/>session, tools, safety rules"]
    jobs["Jobs<br/>read · write in a sandbox · control"]
    page <-- "WebSocket on 127.0.0.1" --> brain
    brain --> jobs
  end
  brain <-- "audio, images, text" --> live["Live voice model<br/>OpenAI Realtime · Gemini Live · xAI"]
  brain -- "snapshots, file content, screenshots" --> claude["Claude<br/>zoom, jobs, summaries"]
```

- **The page** captures the microphone, plays the voice, shares one window and shows what is going
  on. It is plain JavaScript with no build step.
- **The brain** owns the conversation. It talks to the live voice model, decides what the model may
  do, runs the tools and enforces every safety rule. It listens on `127.0.0.1` only, and the page
  needs a secret token that is printed at start-up.
- **The live voice model** hears you and speaks. It cannot touch your computer: it can only call
  the brain's tools (`look_closely`, `run_task`, `task_status`, `stop_task`, `remember`).
- **Jobs** are done by a separate Claude model. The voice model starts a job and tells you the
  result when the brain reports it.

The messages between the page and the brain are defined in one file:
[`protocol/jarvis.v1.json`](protocol/jarvis.v1.json).

## Quick start

### What you need

| | |
|---|---|
| Computer | A Mac (Apple silicon tested). Linux runs the voice loop and read-only jobs; write and control jobs are macOS only |
| Python | 3.12 or newer |
| Browser | Chrome |
| Accounts | An OpenAI API account for the voice. An Anthropic API account for zoom and jobs (optional: without it Jarvis still talks) |
| Node | Only to run the JavaScript tests |

### Steps

1. Get the code.

   ```bash
   git clone https://github.com/Jwuthri/Jarvis.git
   ```

   ```bash
   cd Jarvis
   ```

2. Create the Python environment (exact, pinned versions).

   ```bash
   python3 -m venv .venv
   ```

   ```bash
   .venv/bin/pip install -r requirements.txt
   ```

3. Give the provider packages your keys, in your own shell. Jarvis never reads, stores or prints a
   key: the `openai` and `anthropic` packages find them by themselves.

   ```bash
   export OPENAI_API_KEY=...       # your key, from your OpenAI account
   export ANTHROPIC_API_KEY=...    # your key, from your Anthropic account
   ```

   Do not put keys in a file inside this repository.

4. Start the brain.

   ```bash
   scripts/jarvis-local.sh
   ```

   It prints one line such as `Open http://localhost:8791/#t=...`.

5. Open that address in Chrome, click **Start**, and allow the microphone. Say hello.

Ctrl-C in the terminal stops the brain.

### Try it without any account

The `fake` backend needs no key. It plays a tone back for what you say, so you can check the
microphone, the speaker and the page.

```bash
PYTHONPATH=brain .venv/bin/python -m jarvis serve --backend fake
```

### A good first session

| Try | What should happen |
|---|---|
| Say "Hello, who are you?" | A spoken answer in about a second |
| Talk while it speaks | It stops at once |
| Click **STOP**, then **Resume** | Silence until Resume |
| Click **Share window**, pick one window, ask "what is on my screen?" | It describes the window |
| Ask for a small number or a line of code on that window | It says "one moment" and reads it exactly |
| Ask "find where the port is set in the Jarvis project" | "On it", then the answer a few seconds later |

## Desktop app (macOS)

A desktop app replaces the Chrome page: one window and a menu-bar item. It starts the brain itself,
so there is no terminal and no URL. It is new: its echo, Interrupt, mouse-and-keyboard choices and
its own cursor **have not run on a real Mac yet**; the Chrome page keeps working. Details, decisions and limits: [`desktop/README.md`](desktop/README.md).

Build it once on your Mac:

1. Xcode's command-line tools, Rust and the Tauri command-line tool (pinned version):

   ```bash
   xcode-select --install
   ```

   ```bash
   curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
   ```

   ```bash
   cargo install tauri-cli --version "=2.13.1" --locked
   ```

2. The Python environment of [Quick start](#steps), step 2 (the app runs the brain from `.venv`).

3. Build the app:

   ```bash
   cd desktop/app && cargo tauri build --bundles app
   ```

4. Open `desktop/target/release/bundle/macos/Jarvis.app`. In the **Keys** panel, save your OpenAI and
   Anthropic keys (they go to the macOS Keychain and only to the brain), click **Restart brain**, then
   **Start**.

Check first, in this order: the badge leaves "starting the brain"; the Keys panel shows your keys;
Start asks for the microphone; with **Sound** on "Speakers" Jarvis does not interrupt itself, and
talking over it, **Interrupt** or Space stops it; STOP works. To measure the echo on your Mac, run
`desktop/target/release/bundle/macos/Jarvis.app/Contents/MacOS/jarvis --echo-probe` and keep the table
it prints. The full list is
in [`desktop/README.md`](desktop/README.md#first-launch-what-to-check).

A locally built app is signed ad hoc, so macOS may ask again for the microphone, the camera and the
Keychain after each rebuild. For **Mouse and keyboard** (in the background or with your mouse), grant
Screen Recording and Accessibility to **Jarvis**, which starts the brain, not to the terminal (to
verify on your Mac).

## Using Jarvis

| You | Jarvis |
|---|---|
| Speak | Answers by voice. The page shows both sides as text |
| Speak over it | Stops talking. Words you did not hear are forgotten |
| Type in the text box | Same as speaking |
| **STOP**, or Esc twice | Stops speech, tools and jobs. Nothing runs until **Resume** |
| Say "Jarvis, stop" (also "stop stop", "cancel everything") | Same as STOP |
| **Share window** | Sends a still image of that one window, at most about one every two seconds, only when it changed. Sharing the whole screen is refused |
| Ask about small text | Jarvis takes one sharp snapshot and Claude reads it |
| **Camera** | Sends a still image from the camera now and then. Off by default and after every reload |
| Ask for something that needs your files | Starts a job (next section) |
| Stay quiet for 90 s | Jarvis goes to sleep; speak, click or press Space to wake it |

The page always shows the state: off, connecting, listening, hearing, thinking, speaking, standby,
capped, or stopped.

## Jobs: read, write, control

The voice model cannot read or change anything itself. It starts a **job**, and a Claude worker does
the work. One job runs at a time. You can always stop it: STOP, "Jarvis, stop", or "stop the job".

| | Read | Write | Control |
|---|---|---|---|
| Can do | List, read and search files | Also create and edit files and run commands | See the whole screen. Dry run (default): show what it would click and type. Drive: really click and type |
| Where | Folders from `--read-root` (default: your home folder) | Only folders from `--write-root` | The whole Mac |
| Your consent | None (reading only) | **One click on Allow** per job | **One click on Allow** per job |
| Protection | Hidden folders, credential folders and secret-looking files are refused; secrets in results are masked | Every command runs in an OS sandbox: no network, no access outside the folders. An undo snapshot is taken first | Refused in terminals, password managers and system settings; no typing into password fields; stops when you move the mouse |
| Undo | Nothing to undo | Yes: one button, or `jarvis undo` | **No** |
| On by default | Yes | No: needs `--write-root` | No: needs `--allow-control`; real input also needs `--control-mode drive` |

Only a click answers the Allow card. Nothing a model says, and no text on the screen or in a file,
can answer it. No answer within 60 seconds means no.

### Write jobs

```bash
scripts/jarvis-local.sh 8791 --write-root ~/code/my-project
```

- At start-up the brain tests the sandbox for real (it tries to write, read and connect outside the
  folder and expects every attempt to fail). If the test does not pass, write jobs stay **off** and
  one log line says why. Commands never run without the sandbox.
- Commands cannot use the network unless you add `--worker-network`.
- `--tool-path DIR` lets commands use programs from one more folder.
- Git settings and hooks of an existing repository are locked while a job runs, because git would
  run them later outside the sandbox.
- Undo: the **Undo changes** button after the job, or from a terminal:

  ```bash
  PYTHONPATH=brain .venv/bin/python -m jarvis undo --list
  ```

  ```bash
  PYTHONPATH=brain .venv/bin/python -m jarvis undo <id>
  ```

  Undo puts the folder back as it was before the job. What was there at the time of the undo is kept
  next to it as `<folder>.before-undo-<time>`, so nothing is lost.

Check the sandbox on your machine first (it uses temporary folders only):

```bash
PYTHONPATH=brain:. .venv/bin/python -m tests.live.sandbox_selftest
```

### Control jobs

A control job has two modes. The safe one is the default.

| | Dry run (default) | Drive |
|---|---|---|
| Start with | `--allow-control` | `--allow-control --control-mode drive` |
| Sees the screen | Yes | Yes |
| Clicks and types | **Never.** The dry-run driver has no access to the code that posts mouse and keyboard events | Yes |
| What you see | Steps such as "would click at 512, 300" and "would type 12 characters", and a result that ends "(dry run: nothing was clicked or typed)" | The real actions |
| macOS permission | Screen Recording | Screen Recording and Accessibility |
| Your consent | One click on **Allow dry run** | One click on **Allow control** |
| How to stop | Move the mouse, say "Jarvis, stop", or click STOP | The same |

A dry run sees only the screen as it is now. Steps that depend on an earlier step (a menu that
opens, a page that loads) are a plan, and Jarvis says which ones it could not verify.

> **Read this before drive mode.** A drive job is **not sandboxed**. It can do what you can do with
> the mouse and the keyboard, and it cannot be undone. It has never been run on a real screen. Try a
> dry run of the same request first, keep the first drive jobs harmless, and watch them.
>
> In both modes, screenshots of your whole screen go to Anthropic while the job runs.

**Try a dry run**

1. Grant **Screen Recording** to your terminal app (System Settings > Privacy & Security), then
   restart the terminal. Leave Accessibility off: a dry run does not need it.
2. Check the set-up. This only reads; it moves nothing. It prints which mode would be on.

   ```bash
   PYTHONPATH=brain:. .venv/bin/python -m tests.live.control_selftest
   ```

3. Start the brain. The log shows one line `control ON (dry run): ...`.

   ```bash
   scripts/jarvis-local.sh 8791 --allow-control
   ```

4. Ask for something harmless, for example "open the Calendar app and show tomorrow". Click
   **Allow dry run** and keep your hands off the mouse. The pointer must not move.

**Drive mode**

1. Also grant **Accessibility** to your terminal app, and restart the terminal.
2. Optional: watch the self-test move the pointer around a small square (it types nothing).

   ```bash
   PYTHONPATH=brain:. .venv/bin/python -m tests.live.control_selftest --i-will-watch
   ```

3. Start the brain. The log shows `control ON (drive): ...`.

   ```bash
   scripts/jarvis-local.sh 8791 --allow-control --control-mode drive
   ```

Rules the brain checks before every single action, in both modes:

| Rule | Detail |
|---|---|
| Stop | STOP, the stop phrase, or a stopped job: no further action. In drive mode held keys and buttons are released |
| You moved the mouse | The pointer is more than 8 points from where Jarvis left it: the job ends. In a dry run Jarvis never moves the pointer, so any movement is yours |
| App in front | No input into terminals, password managers, System Settings, Script Editor, Automator, Shortcuts, Activity Monitor, and some editors with a built-in terminal. `--control-allow-app BUNDLE_ID` removes one entry |
| Password fields | No typing while a password field has the focus |
| Dangerous keys | Log out, lock, restart, shut down and force quit are refused |
| Limits | 50 actions, 10 minutes, at most one action every 150 ms |

A dry run shows these refusals too, so you see what drive mode would have refused on the screen as
it is now.

## Voice providers

| `--backend` | Default model | Extra package | Credentials | Status |
|---|---|---|---|---|
| `openai` | `gpt-realtime-2.1` | in `requirements.txt` | `OPENAI_API_KEY` in your shell | Measured |
| `gemini` | `gemini-live-1` (`--model gemini-4-live` also works) | `pip install 'google-genai==3.9.0'` | `GEMINI_API_KEY`; or `--gemini-platform vertex` with Google application default credentials | Never run |
| `xai` | `grok-voice-3.0` | none | Your own function, see below | Never run |
| `fake` | a parrot | none | none | For testing the page |

```bash
PYTHONPATH=brain .venv/bin/python -m jarvis serve --backend gemini
```

What differs from OpenAI, so you know what to expect:

| Provider | Difference |
|---|---|
| Gemini | It cannot erase what it said. After an interruption it may refer to words you never heard |
| Gemini | Old screen images stay in its memory for a while after you stop sharing |
| Gemini | Interrupting near the end of a reply depends on a server signal the documentation does not confirm |
| xAI | No vision: window sharing, zoom and the camera are off |
| xAI | Billed per connected minute, also in silence; no session resume |

**xAI credentials.** The brain never reads an xAI key. You write one small async function that
returns a short-lived client secret, and name it with `--xai-secret-source module:function`:

```python
# my_xai.py, somewhere on PYTHONPATH and outside this repository
import json, os, urllib.request

async def mint() -> str:
    request = urllib.request.Request(
        "https://api.grok.com/v1/realtime/client_secrets",
        data=json.dumps({"expires_after": {"seconds": 60}}).encode(),
        headers={"Authorization": f"Bearer {os.environ['XAI_API_KEY']}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        body = json.load(response)
    return body["value"]  # the documentation does not give the response shape: check it once
```

The smoke scripts `tests/live/gemini_smoke.py` and `tests/live/xai_smoke.py` check the assumptions
these two adapters rest on. They cost money; read their first lines before running them.

## Memory, cost caps, standby

**Memory.** Say "remember that I prefer metric units". The fact is stored on your Mac and given to
the model at the start of later sessions, marked as notes and never as instructions. The **Memory**
panel lists the facts and deletes them; no model can delete one. At the end of a session a short
summary (at most five lines) is written by Claude. `--no-memory` turns all of it off.

**Cost.** The page shows dollars for this session, the last hour and today. Two caps stop spending:

| Option | Default | Effect when reached |
|---|---|---|
| `--cap-hour-usd` | 3 | The voice connection closes; the page shows "capped" and a Resume button |
| `--cap-day-usd` | 10 | Also stops a running job and refuses new ones |

At 80 % Jarvis tells you once. `0` means no cap. Prices are list prices read on 2026-12-19, in
[`brain/jarvis/lifecycle/cost.py`](brain/jarvis/lifecycle/cost.py); the meter is an estimate, not a
bill. `--prices FILE` replaces or adds prices.

**Standby.** After 90 quiet seconds (`--standby-after-s`) the brain closes the provider connection,
so nothing is billed and no audio leaves your Mac. Your voice, a click, Space or typed text wakes
it; the last two seconds of audio are kept in memory so your first words are not lost. After a wake
or a dropped connection the model gets the last ten turns again, as heard. `--no-wake-on-voice`
limits waking to click, Space and text.

## What leaves your Mac, what is stored

| Data | Goes to | Stored on disk |
|---|---|---|
| Microphone audio | The live voice provider, while Jarvis is awake | No |
| Images of the shared window, camera images | The live voice provider | No |
| Zoom snapshot | Anthropic (one call) | No |
| File content read by a job | Anthropic | No |
| Screenshots of a control job (dry run and drive) | Anthropic | No (a temporary file exists for a moment and is removed) |
| The job's result | Only a short summary goes to the voice provider | No |
| Audit log of jobs | Nowhere | `~/.jarvis/audit/`: paths, commands, exit codes. Never file content, command output, typed text or images |
| Undo snapshots | Nowhere | `~/.jarvis/undo/` (the 10 newest) |
| Memory facts and summaries | Given to the voice provider at the start of a session | `~/.jarvis/memory/` |
| Spending totals | Nowhere | `~/.jarvis/usage/` |

Files in `~/.jarvis` are readable by you only. `--state-dir` moves the folder.

Text on your screen, in your files and in memory is treated as data. The models are told never to
follow instructions found there, and the brain never lets such text answer a consent card.

## All options

`scripts/jarvis-local.sh [PORT] [options]` runs `jarvis serve --backend openai` from `.venv`. For
another backend call `python -m jarvis serve` yourself, as shown above. `--help` prints everything.

| Group | Option | Default | Meaning |
|---|---|---|---|
| Basics | `--backend` | required | `openai`, `gemini`, `xai` or `fake` |
| | `--port` | 8791 | Port on 127.0.0.1 |
| | `--model`, `--voice` | per provider | Voice model and voice |
| | `--language` | `en-US` | Language tag |
| Turn taking | `--turn-detection` | `server_vad` | OpenAI: `server_vad` or `semantic_vad` |
| | `--vad-silence-ms` | provider's | Silence that ends your turn (OpenAI, Gemini) |
| | `--vad-eagerness` | provider's | OpenAI with `semantic_vad` |
| | `--transcription-model` | per provider | Model that writes down what you say |
| Gemini | `--gemini-platform` | `developer` | `developer` or `vertex` |
| | `--gemini-start-sensitivity`, `--gemini-end-sensitivity`, `--gemini-media-resolution` | provider's | Fine tuning |
| xAI | `--xai-secret-source` | required for xai | `module:function` that returns a client secret |
| | `--xai-reasoning-effort` | `high` | `high` or `none` |
| Zoom | `--look-model` | `claude-haiku-5-5` | Model that reads snapshots |
| Jobs | `--worker-model` | `claude-sonnet-5-5` | Model of read and write jobs |
| | `--read-root` | your home folder | Folder jobs may read (repeatable) |
| | `--write-root` | none | Folder write jobs may change (repeatable) |
| | `--tool-path` | none | Extra folder of programs for sandboxed commands |
| | `--worker-network` | off | Network for sandboxed commands |
| Control | `--allow-control` | off | Offer control jobs (a dry run unless `--control-mode drive`) |
| | `--control-mode` | `dry-run` | `dry-run` shows what Jarvis would do; `drive` uses the mouse and keyboard |
| | `--control-model` | `claude-sonnet-5-5` | Model of control jobs |
| | `--control-allow-app` | none | Take one app off the deny list |
| Memory | `--no-memory` | memory on | No memory at all |
| | `--summary-model` | `claude-haiku-5-5` | Model that writes session summaries |
| Cost | `--cap-hour-usd`, `--cap-day-usd` | 3, 10 | Caps; 0 = none |
| | `--prices` | built-in | JSON file of prices |
| Standby | `--standby-after-s` | 90 | Quiet seconds before sleep; 0 = never |
| | `--no-wake-on-voice` | voice wakes | Wake by click, Space or text only |
| Storage | `--state-dir` | `~/.jarvis` | Audit log, undo, memory, usage |
| | `--audit-dir` | `<state-dir>/audit` | Audit log folder |

## Tests

No account and no network are needed for these:

```bash
PYTHONPATH=brain python3 -m unittest discover -s tests -t .
```

```bash
node --test web/tests/
```

`make test` runs both. Expect about 1,400 Python tests, all passing (about 12 are skipped
when the `websockets` package is not installed), and 189 JavaScript tests. The real sandbox tests run on macOS only and take about a minute.

Scripts under `tests/live/` talk to real services or to your real machine:

| Script | What it checks | Cost |
|---|---|---|
| `sandbox_selftest` | The sandbox on this machine | Free |
| `control_selftest` | Permissions and tools for control jobs | Free |
| `openai_smoke` | Latency and barge-in against OpenAI | Paid |
| `look_smoke`, `worker_smoke` | Zoom and read-only jobs against Anthropic | Paid |
| `gemini_smoke`, `xai_smoke` | The assumptions of the two untested adapters | Paid |

## Project layout

```text
brain/jarvis/
  __main__.py, config.py     command line
  server.py, wire.py         WebSocket server and message framing
  session.py                 the conversation: turns, interruption, STOP, standby, replay
  live/                      voice providers: openai, gemini, xai, fake
  tools/                     tools the voice model may call
  worker/                    jobs: file tools, sandbox, undo, audit, secret masking
  control/                   control jobs: screen, mouse, keyboard, guards, the dry-run driver
  lifecycle/                 image pacing, cost meter, voice wake
  memory.py                  facts and session summaries
protocol/jarvis.v1.json      every message between page and brain
web/                         the Chrome page (plain JavaScript)
desktop/                     the desktop app: Rust core (Tauri) and its window
scripts/jarvis-local.sh      start script
tests/                       unit, integration and live scripts
```

## Known limits

- A dry run plans from one view of the screen; it cannot see what an action would change.
- Control jobs check only the app in front. A click on a visible window of another app, the Dock
  and the menu bar are not checked. Only mouse movement takes over, not a key press.
- Write jobs: a command can learn whether a path outside the folder exists (not read it). Files that
  other tools run later (`Makefile`, `package.json` scripts, `.envrc`) are not checked: review what a
  job changed before you run it yourself. Undo restores them.
- Write jobs are off on Linux: its sandbox cannot yet block every change outside the folder.
- The sandbox uses `sandbox-exec`, which Apple has deprecated but still ships. Tested on macOS 27.3,
  Apple silicon only.
- The cost meter is an estimate. Transcription models are not priced.
- One job at a time. One brain per state folder.

## Credits and license

The idea of an assistant that sees the screen and acts on it, and several design choices, come from
reading [freefall](https://github.com/walidboulanouar/freefall). Jarvis shares no code with it.

No license has been chosen yet. Until one is added, the usual copyright rules apply.
