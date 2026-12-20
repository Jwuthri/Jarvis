# Jarvis

A voice assistant for your own Mac, in the spirit of Iron Man's Jarvis. You talk, it answers at
once, you can interrupt it. It can see a window you share, read small text on it, look through your
camera, read your files, change files inside folders you allow, and (opt-in) use the mouse and
keyboard.

Everything runs on your computer: a small Python program (the **brain**) and one page in Chrome.
The only things that leave the machine are the calls to the model providers you choose.

> **Status: early.** The voice loop, interruption, the STOP switch, window sharing, the zoom tool
> and read-only jobs were measured against the real OpenAI and Anthropic APIs. Everything else,
> including every other provider you can pick in [Settings](#settings), is covered by automated
> tests with fakes and has **not** run against a real model or a real screen yet. The table in
> [What works](#what-works) says which is which. Start with the parts marked "measured".

---

## Contents

- [What works](#what-works)
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Desktop app (macOS)](#desktop-app-macos)
- [Using Jarvis](#using-jarvis)
- [Settings](#settings)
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
| Settings screen | Pick the provider and model of each role, access and limits; Apply restarts the brain and the page reconnects | Fakes, plus a scripted run against a real brain with the fake voice. Not yet used by hand in Chrome |
| OpenAI, Google, xAI and OpenRouter for zoom, jobs, control and summaries | Other chat models than Claude | Written from the public documentation. **Never run** against the real services |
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
  brain -- "snapshots, file content, screenshots" --> chat["Chat models<br/>zoom, jobs, control, summaries<br/>Claude · OpenAI · Gemini · xAI · OpenRouter"]
```

- **The page** captures the microphone, plays the voice, shares one window and shows what is going
  on. It is plain JavaScript with no build step.
- **The brain** owns the conversation. It talks to the live voice model, decides what the model may
  do, runs the tools and enforces every safety rule. It listens on `127.0.0.1` only, and the page
  needs a secret token that is printed at start-up.
- **The live voice model** hears you and speaks. It cannot touch your computer: it can only call
  the brain's tools (`look_closely`, `run_task`, `task_status`, `stop_task`, `remember`).
- **Jobs** are done by a separate chat model (Claude by default). The voice model starts a job and
  tells you the result when the brain reports it.

The messages between the page and the brain are defined in one file:
[`protocol/jarvis.v1.json`](protocol/jarvis.v1.json).

## Quick start

### What you need

| | |
|---|---|
| Computer | A Mac (Apple silicon tested). Linux runs the voice loop and read-only jobs; write and control jobs are macOS only |
| Python | 3.12 or newer |
| Browser | Chrome |
| Accounts | With the default setup: an OpenAI API account for the voice and an Anthropic API account for zoom and jobs (optional: without it Jarvis still talks). Other setups need other accounts: see [Settings](#settings) |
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

3. Set your keys in your own shell. Jarvis never stores or prints a key, and keys are never typed
   into the page.

   ```bash
   export OPENAI_API_KEY=...       # your key, from your OpenAI account
   export ANTHROPIC_API_KEY=...    # your key, from your Anthropic account
   ```

   Do not put keys in a file inside this repository. Other providers use other keys: see
   [Keys](#keys).

4. Start the brain.

   ```bash
   scripts/jarvis-local.sh
   ```

   It prints one line such as `Open http://localhost:8791/#t=...`.

5. Open that address in Chrome, click **Start**, and allow the microphone. Say hello.
   **Settings** (next to **Memory**) shows who does what and lets you change it.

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
| Ask about small text | Jarvis takes one sharp snapshot and the Zoom model reads it |
| **Camera** | Sends a still image from the camera now and then. Off by default and after every reload |
| Ask for something that needs your files | Starts a job (next section) |
| Stay quiet for 90 s | Jarvis goes to sleep; speak, click or press Space to wake it |

The page always shows the state: off, connecting, listening, hearing, thinking, speaking, standby,
capped, or stopped.

## Settings

Click **Settings** in the page. Jarvis has five roles, and each one can use its own provider and
model:

| Role | What it does | Default |
|---|---|---|
| Voice | Hears you and speaks | OpenAI `gpt-realtime-2.1`, voice `marin` |
| Zoom (look closely) | Reads small text on a window you share | Claude Haiku 5.5 |
| Jobs (read and write files) | Reads your files and, if you allow it, changes them | Claude Sonnet 5.5 |
| Control (mouse and keyboard) | Control jobs (off until you allow them) | Claude Sonnet 5.5 |
| Memory summaries | Writes the short summary of each conversation | Claude Haiku 5.5 |

The line under the buttons always shows the roles in use, for example
`Voice: OpenAI gpt-realtime-2.1 | Zoom: Claude Haiku 5.5 | Jobs: Claude Sonnet 5.5 | Control: off | Memory: Claude Haiku 5.5`.

### Quick setups

| Button | Voice | Everything else | Keys |
|---|---|---|---|
| Recommended | OpenAI | Claude | Two: OpenAI and Anthropic |
| All OpenAI | OpenAI | OpenAI | One |
| All Google | Gemini Live | Gemini | One |
| All xAI | Grok Voice | Grok, except Control (xAI cannot run control jobs; Control stays as it is) | One |
| OpenRouter | OpenAI (OpenRouter has no live voice) | OpenRouter, Claude models by default | Two: OpenAI and OpenRouter |

A quick setup changes only the roles, never access or limits.

### Tested or not

Each model in the lists says **tested** or **not tested yet**. Tested means measured on the real
model in that role. Only three are:

- Voice: OpenAI `gpt-realtime-2.1`
- Zoom: Claude Haiku 5.5
- Jobs: Claude Sonnet 5.5, **read jobs only** (write jobs ran with fakes)

Everything else, including the Recommended setup's Control and Memory, is not tested yet. You can
also type a model id that is not in a list ("Other model..."); it is not tested, and if Jarvis has no
price for it its calls are not counted in the spending caps.

### Providers per role

| Provider | Voice | Zoom | Jobs | Control | Memory | Key | Package |
|---|---|---|---|---|---|---|---|
| Anthropic (Claude) | no | **tested** (Haiku 5.5) | **tested**, read jobs only (Sonnet 5.5) | not tested yet | not tested yet | `ANTHROPIC_API_KEY` | `anthropic==2.3.0` |
| OpenAI | **tested** (`gpt-realtime-2.1`) | not tested yet | not tested yet | not tested yet | not tested yet | `OPENAI_API_KEY` | `openai==3.42.1` |
| Google (Gemini) | not tested yet | not tested yet | not tested yet | not tested yet | not tested yet | `GEMINI_API_KEY` or `GOOGLE_API_KEY` | `google-genai==3.9.0` |
| xAI (Grok) | not tested yet | not tested yet | not tested yet | **not available** | not tested yet | `XAI_API_KEY` | `openai==3.42.1` (none for the voice) |
| OpenRouter | no | not tested yet | not tested yet | not tested yet | not tested yet | `OPENROUTER_API_KEY` | `openai==3.42.1` |

`requirements.txt` installs `openai` and `anthropic`. For Google choices also run
`.venv/bin/pip install google-genai==3.9.0`.

### Keys

The block **Keys needed for this setup** lists each provider your choices use: `ready`,
`key not found`, or `package missing` with the command that installs it. Keys are never entered in
the page; text that looks like a key is refused in every field.

Set each key where Jarvis is started: in the terminal that runs it, or, if you use a desktop app that starts Jarvis, in its Keys section (it keeps them in the system keychain and passes them to Jarvis when it starts it). A key set later needs a restart of Jarvis.

- The `openai`, `anthropic` and `google-genai` packages read their own keys.
- The brain reads `XAI_API_KEY` for xAI (to get a short-lived secret for the voice, and for the chat
  models) and sends it only to `api.grok.com`. If you would rather keep that key out of the brain,
  `--xai-secret-source module:function` names your own async function that returns a fresh xAI
  client secret for the voice.
- Likewise the brain reads `OPENROUTER_API_KEY` and sends it only to `openrouter.ai`.

### OpenRouter

One OpenRouter key runs zoom, jobs, control and summaries on many models. Model ids there are
`vendor/model`, for example `anthropic/claude-sonnet-5.5`. OpenRouter passes your data on to the
company that runs the chosen model: its maker, or a cloud that hosts it (such as Amazon Bedrock,
Microsoft Azure or Google). The cost of each call is read from OpenRouter's answer, so every
OpenRouter model counts in the spending caps.

### Apply

**Apply** checks every value, then:

- asks you to confirm first when the change gives Jarvis more: a new folder, the internet for
  commands, control jobs or a new app for them, a higher or removed spending cap, a model with no
  price, memory turned on, or data (what you say, files, window images, screenshots, summaries)
  going to another company;
- saves the settings and restarts the brain in place: same address, same token. The page
  reconnects by itself and says **Applied**, or, if the new settings cannot start, that Jarvis is
  back on the previous ones and nothing was saved;
- ends the current conversation. Click **Start** to talk again. STOP stays on if it was on. The
  **Undo changes** button of the last job goes away; `python -m jarvis undo --list` still works.

Apply is refused while a job runs or waits for your Allow, an undo runs, an Allow card is open, a
spending cap is reached, or a tool is running; the page says which. Apply again when it has ended.

### Where settings live, and start flags

- `~/.jarvis/settings.json` (or `--state-dir`), readable by you only, written only by Apply. Jarvis
  refuses to start on a file that is invalid, writable by others or not yours, and says which entry
  is wrong. A folder in it that no longer exists is not an error: it is shown as missing and its
  access is off until the folder is back.
- A start flag wins over the file, and the file wins over the default. A setting given by a flag is
  locked on the screen, with the saved value shown under it; a flag value is never saved.
- Access is one group: if you give any of `--read-root`, `--write-root`, `--worker-network`,
  `--allow-control`, `--control-mode` or `--control-allow-app`, all six access settings come from
  the flags and the defaults, not from the file. So `--allow-control` alone always means a dry run
  with no extra apps. One log line at start says where access came from.

### Check a provider

Nothing but the parts marked tested has run on a real model. To try another provider:

1. Install its package and set its key (see the table above), then start Jarvis.
2. Keep the Recommended voice, so a voice problem cannot hide a problem of the other roles. Set
   Zoom, Jobs and Memory (and Control, in a dry run) to that provider's default models, and Apply.
   Models from the lists have a price, so the spending caps count their calls. The keys block
   should say `ready`.
3. Share a window with small text and ask Jarvis to read it (zoom). Ask it to list the files of a
   folder (read job). With control on, ask for something harmless, such as opening Calendar (dry
   run). Talk three turns, click STOP, and open **Memory**: a summary appears.
4. Watch the provider's own usage page while you do it.

If something fails, the page's message and the brain's log lines that contain `worker model`,
`zoom model`, `summary`, `voice` or `job-` say why. No key appears in them.

## Jobs: read, write, control

The voice model cannot read or change anything itself. It starts a **job**, and a worker model (the
Jobs role in Settings, Claude by default) does the work. One job runs at a time. You can always stop
it: STOP, "Jarvis, stop", or "stop the job".

| | Read | Write | Control |
|---|---|---|---|
| Can do | List, read and search files | Also create and edit files and run commands | See the whole screen. Dry run (default): show what it would click and type. Drive: really click and type |
| Where | Folders Jarvis may read (default: your home folder) | Only folders Jarvis may change | The whole Mac |
| Your consent | None (reading only) | **One click on Allow** per job | **One click on Allow** per job |
| Protection | Hidden folders, credential folders and secret-looking files are refused; secrets in results are masked | Every command runs in an OS sandbox: no network, no access outside the folders. An undo snapshot is taken first | Refused in terminals, password managers and system settings; no typing into password fields; stops when you move the mouse |
| Undo | Nothing to undo | Yes: one button, or `jarvis undo` | **No** |
| On by default | Yes | No: needs a folder Jarvis may change | No: needs control allowed; real input also needs drive mode |

Each of these is set in **Settings > Access and limits**, or with the start flags shown below (a
flag locks the setting on the screen).

Only a click answers the Allow card. Nothing a model says, and no text on the screen or in a file,
can answer it. No answer within 60 seconds means no.

### Write jobs

Add the folder under **Folders Jarvis may change** in Settings, or start with:

```bash
scripts/jarvis-local.sh 8791 --write-root ~/code/my-project
```

- At start-up the brain tests the sandbox for real (it tries to write, read and connect outside the
  folder and expects every attempt to fail). If the test does not pass, write jobs stay **off** and
  one log line says why. Commands never run without the sandbox.
- Commands cannot use the network unless you allow it (Settings, or `--worker-network`).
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
> In both modes, screenshots of your whole screen go to the provider of the Control role while the
> job runs (Anthropic by default). The Allow card names it. Control jobs cannot run on xAI.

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

Choose the voice in Settings, or with `--backend` at start (which locks it on the screen).

| Voice provider (`--backend`) | Default model | Extra package | Credentials | Status |
|---|---|---|---|---|
| `openai` | `gpt-realtime-2.1` | in `requirements.txt` | `OPENAI_API_KEY` | Measured |
| `gemini` | `gemini-live-1` (`gemini-4-live` also works) | `pip install 'google-genai==3.9.0'` | `GEMINI_API_KEY`; or `--gemini-platform vertex` with Google application default credentials | Never run |
| `xai` | `grok-voice-3.0` | none | `XAI_API_KEY`, or your own `--xai-secret-source` function | Never run |
| `fake` | a parrot | none | none | For testing the page (start flag only) |

What differs from OpenAI, so you know what to expect:

| Provider | Difference |
|---|---|
| Gemini | It cannot erase what it said. After an interruption it may refer to words you never heard |
| Gemini | Old screen images stay in its memory for a while after you stop sharing |
| Gemini | Interrupting near the end of a reply depends on a server signal the documentation does not confirm |
| xAI | The voice model takes no images: it cannot see a shared window or the camera. Zoom still reads a shared window when you ask, because the Zoom model, not the voice, gets the snapshot |
| xAI | Billed per connected minute, also in silence; no session resume |

The smoke scripts `tests/live/gemini_smoke.py` and `tests/live/xai_smoke.py` check the assumptions
these two adapters rest on. They cost money; read their first lines before running them.

## Memory, cost caps, standby

**Memory.** Say "remember that I prefer metric units". The fact is stored on your Mac and given to
the model at the start of later sessions, marked as notes and never as instructions. The **Memory**
panel lists the facts and deletes them; no model can delete one. At the end of a session a short
summary (at most five lines) is written by the Memory model (Claude Haiku 5.5 by default). Memory can
be turned off in Settings or with `--no-memory`.

**Cost.** The page shows dollars for this session, the last hour and today. Two caps stop spending:

| Option | Default | Effect when reached |
|---|---|---|
| `--cap-hour-usd` | 3 | The voice connection closes; the page shows "capped" and a Resume button |
| `--cap-day-usd` | 10 | Also stops a running job and refuses new ones |

At 80 % Jarvis tells you once. `0` means no cap. Both caps can also be set in Settings. Prices are
list prices: voice models in [`brain/jarvis/lifecycle/cost.py`](brain/jarvis/lifecycle/cost.py),
the other models in [`brain/jarvis/claude_prices.py`](brain/jarvis/claude_prices.py). OpenRouter
calls cost what OpenRouter reports for each one. The meter is an estimate, not a bill.
`--prices FILE` replaces or adds voice prices. A model with no price is not counted in the caps; a
voice model with no price turns the hour cap off.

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
| Zoom snapshot | The Zoom provider (one call) | No |
| File content read by a job | The Jobs provider | No |
| Screenshots of a control job (dry run and drive) | The Control provider | No (a temporary file exists for a moment and is removed) |
| The conversation, for its summary | The Memory provider | The summary, in `~/.jarvis/memory/` |
| The job's result | Only a short summary goes to the voice provider | No |
| Settings | Nowhere | `~/.jarvis/settings.json`: providers, model ids, voice, folders, limits. Never a key |
| Audit log of jobs and of each Apply | Nowhere | `~/.jarvis/audit/`: paths, commands, exit codes, the names of changed settings. Never file content, command output, typed text or images |
| Undo snapshots | Nowhere | `~/.jarvis/undo/` (the 10 newest) |
| Memory facts and summaries | Given to the voice provider at the start of a session | `~/.jarvis/memory/` |
| Spending totals | Nowhere | `~/.jarvis/usage/` |

With the defaults, every provider above except the voice is Anthropic. With OpenRouter, the data goes
to OpenRouter, which passes it on to the company that runs the chosen model.

Files in `~/.jarvis` are readable by you only. `--state-dir` moves the folder.

Text on your screen, in your files and in memory is treated as data. The models are told never to
follow instructions found there, and the brain never lets such text answer a consent card.

## All options

`scripts/jarvis-local.sh [PORT] [options]` runs `jarvis serve` from `.venv`. `--help` prints
everything.

Every option below that is also a setting of the Settings screen overrides `settings.json` for this
run and locks that setting on the screen. "Settings" in the Default column means: the saved value,
else the default shown.

| Group | Option | Default | Meaning |
|---|---|---|---|
| Basics | `--backend` | Settings, else `openai` | Voice provider: `openai`, `gemini`, `xai`, or `fake` (no provider) |
| | `--port` | 8791 | Port on 127.0.0.1 |
| | `--model`, `--voice` | Settings, else per provider | Voice model and voice |
| | `--language` | Settings, else `en-US` | Language tag |
| Turn taking | `--turn-detection` | `server_vad` | OpenAI: `server_vad` or `semantic_vad` |
| | `--vad-silence-ms` | provider's | Silence that ends your turn (OpenAI, Gemini) |
| | `--vad-eagerness` | provider's | OpenAI with `semantic_vad` |
| | `--transcription-model` | per provider | Model that writes down what you say |
| Gemini | `--gemini-platform` | `developer` | `developer` or `vertex` |
| | `--gemini-start-sensitivity`, `--gemini-end-sensitivity`, `--gemini-media-resolution` | provider's | Fine tuning |
| xAI | `--xai-secret-source` | none: the brain uses `XAI_API_KEY` | `module:function` that returns a client secret |
| | `--xai-reasoning-effort` | `high` | `high` or `none` |
| Zoom | `--look-provider`, `--look-model` | Settings, else `anthropic`, `claude-haiku-5-5` | Provider and model that read snapshots |
| Jobs | `--worker-provider`, `--worker-model` | Settings, else `anthropic`, `claude-sonnet-5-5` | Provider and model of read and write jobs |
| | `--read-root` | Settings, else your home folder | Folder jobs may read (repeatable) |
| | `--write-root` | Settings, else none | Folder write jobs may change (repeatable) |
| | `--tool-path` | none | Extra folder of programs for sandboxed commands |
| | `--worker-network` | Settings, else off | Network for sandboxed commands |
| Control | `--allow-control` | Settings, else off | Offer control jobs (a dry run unless `--control-mode drive`) |
| | `--control-mode` | `dry-run` | `dry-run` shows what Jarvis would do; `drive` uses the mouse and keyboard |
| | `--control-provider`, `--control-model` | Settings, else `anthropic`, `claude-sonnet-5-5` | Provider and model of control jobs |
| | `--control-allow-app` | none | Take one app off the deny list |
| Memory | `--no-memory` | Settings, else memory on | No memory at all |
| | `--summary-provider`, `--summary-model` | Settings, else `anthropic`, `claude-haiku-5-5` | Provider and model that write session summaries |
| Cost | `--cap-hour-usd`, `--cap-day-usd` | Settings, else 3, 10 | Caps; 0 = none |
| | `--prices` | built-in | JSON file of voice model prices |
| Standby | `--standby-after-s` | Settings, else 90 | Quiet seconds before sleep; 0 = never |
| | `--no-wake-on-voice` | Settings, else voice wakes | Wake by click, Space or text only |
| Storage | `--state-dir` | `~/.jarvis` | Settings, audit log, undo, memory, usage |
| | `--audit-dir` | `<state-dir>/audit` | Audit log folder |

## Tests

No account and no network are needed for these:

```bash
PYTHONPATH=brain python3 -m unittest discover -s tests -t .
```

```bash
node --test web/tests/
```

`make test` runs both. Expect 1,590 Python tests, all passing (15 are skipped when neither the
`websockets` nor the `openai` package is installed, fewer when they are), and 235 JavaScript tests.
The real sandbox tests run on macOS only and take about a minute.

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
  settings.py, supervisor.py the settings file, its checks, and the restart on Apply
  providers/                 chat models of the other roles: the catalogue, OpenAI, xAI, OpenRouter, Gemini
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
- The cost meter is an estimate. Transcription models are not priced. A model with no price (for
  example one typed by hand) is not counted in the spending caps.
- Control jobs cannot run on xAI in this version: xAI has no computer-use tool, and its
  documentation does not say a screenshot can be returned to a tool call.
- Gemini chat models run on the Gemini Developer API only (`GEMINI_API_KEY` or `GOOGLE_API_KEY`),
  not on Vertex AI.
- The keys block checks only whether an Anthropic key is set in the environment. It can say
  `key not found` while the `anthropic` package still finds credentials another way.
- An OpenRouter model typed by hand that takes no images does not see the shared window or the
  screenshots of control jobs: OpenRouter drops images for such models. Every model in the lists
  takes images.
- A drive-mode control job could open `settings.json` in a plain editor and change it for the next
  start. Jarvis notices such an outside edit at the next Apply, and the start log says where access
  came from.
- One job at a time. One brain per state folder.

## Credits and license

The idea of an assistant that sees the screen and acts on it, and several design choices, come from
reading [freefall](https://github.com/walidboulanouar/freefall). Jarvis shares no code with it.

No license has been chosen yet. Until one is added, the usual copyright rules apply.
