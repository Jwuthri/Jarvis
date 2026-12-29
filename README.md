# Jarvis

A voice assistant for your own Mac, in the spirit of Iron Man's Jarvis. You talk, it answers at
once, you can interrupt it. It can see a window you share, read small text on it, look through your
camera, read your files, change files inside folders you allow, and (opt-in) use the mouse and
keyboard.

## Hybrid voice is the default

**Qwen3-ASR 0.6B** transcribes speech on your Mac. For ordinary questions, **GPT-6 Luna** receives the transcript and relevant tool context through OpenAI, then **Qwen3-TTS Ryan** speaks the answer on your Mac. You need an OpenAI API key for hybrid voice. Jobs, screen control and other tools have separate settings and may send data to other services.

Hybrid routes short calculations directly. Start a difficult question with “Think carefully” to use **GPT-6.1 Terra** at its own API rate. Start with “Answer locally” to keep answers on **Qwen3.5-4B** without tools for the rest of that live session. This depends on speech recognition and installed weights. For reliable offline operation, select **All on this Mac** before speaking.

With `--assistant`, memory and workspace MCP enabled, Jarvis can suggest a skill after three successful runs of the same read-only workflow. Say “Save the suggested skill as weekend,” approve the plan, then say “Run my saved skill called weekend.” [See routing, speech timing, skill limits and the 200-command benchmark](docs/bench-adaptive-voice.md).

With `--assistant`, try “Show a bar chart of apples five, pears eight, and oranges three,” then “Read the second row.” [Explore interactive panels, window monitoring, personal relationships, reminder corrections and research](docs/insights.md).

The [300-scenario hybrid replay](docs/bench-insight-voice.md) passed **276/300** automated checks with **3.10 s** median first-answer latency and **15.29 s** p95. Two further spoken answers contradicted correct results. The replay used recorded synthetic speech, controlled private data and simulated window text. The report separates the full run from the subset replayed after fixes.

The [earlier 200-command hybrid replay](docs/bench-clarity-voice.md) passed **191/200** with **2.10 s** median time to first audio and **6.90 s** p95. The table below uses the earlier matched 100-command set for comparison across profiles.

Choose a profile in **Settings → Models** on Mac or **Settings → Quick setup** in Chrome. Hybrid passed one fewer task than Cloud voice and used about **97% less metered inference spend** in our [100-command comparison](docs/bench-qwen-voice.md).

| Voice profile | Speech and replies | Answer model | Passed | Median to audio | Estimated API cost per 100 |
|---|---|---|---:|---:|---:|
| **Hybrid · Recommended** | Qwen3-ASR and Qwen3-TTS Ryan | GPT-6 Luna | 93/100 | 2.71 s | $0.012 |
| Cloud voice | OpenAI Realtime with Marin | GPT Realtime 2.1 Mini | 94/100 | 1.73 s | $0.417 |
| Local voice | Qwen3-ASR and Qwen3-TTS Ryan | Qwen3.5-4B (4-bit) | 89/100 | 4.73 s | $0 |

These are single runs of recorded voice commands under concurrent load on a 48 GB M5 Pro. Local voice keeps voice inference on the Mac. Choose **All on this Mac** for offline mode. Existing saved choices and explicit launch flags take precedence over defaults.


---

## Contents

- [What works](#what-works)
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Mac app (native)](#mac-app-native)
- [Desktop app (macOS)](#desktop-app-macos)
- [Using Jarvis](#using-jarvis)
- [Native Mac tools, MCP and verification](#native-mac-tools-mcp-and-verification)
- [Browser automation and proactive tasks](#browser-automation-and-proactive-tasks)
- [Chess lab](#chess-lab)
- [Settings](#settings)
- [Jobs: read, write, control](#jobs-read-write-control)
- [Voice providers](#voice-providers)
- [Run everything on this Mac](#run-everything-on-this-mac)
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
| Interruption (barge-in) | Talk over Jarvis and it stops; it remembers only the words you heard | **Measured** with a headset, and used by hand in Chrome. On loudspeakers the default `--echo-guard auto` may need a loud voice; the guard itself: fakes only. See [Loudspeakers](#loudspeakers-jarvis-hearing-itself) |
| STOP / Resume | One button (or Esc twice) stops everything; nothing runs until Resume | **Measured**, and used by hand in Chrome |
| Share a window | Jarvis gets a still image of one window now and then | **Measured**, and used by hand in Chrome |
| Zoom (`look_closely`) | Small text is read from a full-resolution snapshot by Claude | **Measured.** 9 of 9 small code values read per run |
| Read-only jobs | A Claude worker lists, reads and searches your files and reports back | **Measured.** 0 fake secrets leaked in 12 jobs, 54 of 54 denied paths refused, 0 of 10 injected instructions followed |
| Settings screen | Pick the provider and model of each role, access and limits; Apply restarts the brain and the page reconnects | Fakes, plus a scripted run against a real brain with the fake voice. Not yet used by hand in Chrome |
| OpenAI, Google, xAI and OpenRouter for zoom, jobs, control and summaries | Other chat models than Claude | Written from the public documentation. **Never run** against the real services |
| Write jobs | The worker changes files and runs commands inside folders you allow, in an OS sandbox, after an Allow click (per job, per session or never: you choose), with undo | Sandbox **tested for real on macOS** (113 tests). The job itself: fakes only |
| Gemini Live, xAI Grok Voice | Other voice providers | Written from the public documentation. **Never run** against the real services |
| Control jobs | The worker sees the whole screen and, in drive mode, uses mouse and keyboard under the selected permission mode. The default is a **dry run**: it only shows what it would do. **Background mode** works in one app with Jarvis's own cursor while you keep your mouse and keyboard | Fakes only. **Never run** on a real screen. Off by default. Which apps accept background input is unknown until you run its self-test |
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
  brain <-- "transcript and tool context" --> talk["Hybrid answers · GPT-6 Luna"]
  brain <-- "optional cloud audio, images, text" --> live["Live voice model<br/>OpenAI Realtime · Gemini Live · xAI"]
  brain -- "snapshots, file content, screenshots" --> chat["Chat models<br/>zoom, jobs, control, summaries<br/>Claude · OpenAI · Gemini · xAI · OpenRouter"]
```

- **The page** captures the microphone, plays the voice, shares one window and shows what is going
  on. It is plain JavaScript with no build step.
- **The brain** owns the conversation. It talks to the live voice model, decides what the model may
  do, runs the tools and enforces every safety rule. It listens on `127.0.0.1` only, and the page
  needs a secret token that is printed at start-up.
- **The voice pipeline** hears you and speaks. It cannot touch your computer: it can only call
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
| Accounts | With the default setup: an OpenAI API account for hybrid answers and an Anthropic API account for zoom and jobs (optional: without it Jarvis still talks). Other setups need other accounts: see [Settings](#settings) |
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
   .venv/bin/pip install -e '.[mlx-audio]'
   ```

   For hybrid voice on Apple silicon, download **Qwen3-ASR 0.6B** and **Qwen3-TTS 0.6B** in the Mac app’s **Settings → Models**. For a browser-only setup, populate the same model cache from the terminal.

   ```bash
   .venv/bin/hf download mlx-community/Qwen3-ASR-0.6B-8bit
   .venv/bin/hf download mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-8bit
   ```

   For Cloud voice, skip the MLX install and downloads and choose **Cloud voice** in Settings.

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

## Mac app (native)

`app/` holds a native macOS app, `Jarvis.app`, that replaces the Chrome page. It starts the brain by
itself, so there is no terminal and no URL. The web page stays and keeps working.

> **Status: early.** The app builds with the Command Line Tools, and its logic (protocol, audio
> accounting, pacing, the screen model, the capsule's states, the meter, the scope, the control and echo
> choices, cursor placement) has unit tests; its views are rendered to pictures on every CI run. It has
> started and run voice on one Mac. The capsule, the console, the orb and the newer choices have **not
> yet run on a real Mac**: see [Not yet run on a real Mac](#not-yet-run-on-a-real-mac).

| | |
|---|---|
| Needs | macOS 14 or newer, the Command Line Tools (`xcode-select --install`; Xcode is not needed), and the `.venv` from [Quick start](#quick-start) |
| What it is | Swift 6, SwiftUI and AppKit, Apple frameworks only: AVAudioEngine with voice processing (echo cancellation), ScreenCaptureKit, AVFoundation for the camera, Metal for the orb. No web view, no third-party package |
| Size | About 3.7 MB, one process plus the brain. While no session runs it has no audio or capture thread, only a ping every 5 s |

**Build and test**

```bash
swift test --package-path app
```

For everyday use on a Mac with an Apple Development certificate, install one signed copy.

```bash
app/scripts/build-app.sh --install
open /Applications/Jarvis.app
```

The installed app records this checkout's path so it can find the brain and `.venv`. Subsequent
`app/scripts/build-app.sh` runs from this checkout and **Look for Updates…** replace the app in
`/Applications`. The script reuses the installed signer and checks the signing requirements of
both Jarvis and its speech helper before replacing either. If the identity is unavailable or the
requirements no longer match, the installed app stays in place. To select a certificate for the
first installation, set `JARVIS_SIGN_IDENTITY` to its name or fingerprint.

On a checkout without an installation, the plain command makes a release build in `app/build/Jarvis.app`.
Use `--local` to request that development build explicitly. It can be signed ad hoc without a certificate.
Avoid running two copies with the same bundle identifier. Quit and reopen the installed app after a manual build.

`swift test` also renders the main views to PNG files with fixed sample data. Set `JARVIS_SNAPSHOT_DIR`
to keep them. Every CI run
uploads them as the `ui-snapshots` artifact. CI also starts the built app on GitHub's Mac with the
`fake` backend (`app/scripts/launch-check.sh`): once with the capsule alone, once with the console opened
at launch, and once for a session driven by real mouse clicks. In that run the app uses the practice audio
(`JarvisPracticeAudio`), and a small tool (`app/scripts/ui-click.swift`) finds controls by their
accessibility labels and clicks them: the capsule opens and closes the console, **Start** starts the
session, the test voice repeats a tone that stands for speech, and **STOP** in the main window ends it.
The job uploads full-screen pictures of each step and the app's log as the `launch-check` artifact, and
fails when the log does not show the capsule and the console on screen or the session's steps in order.

**Keys.** An app opened from the Finder does not see the keys you exported in your shell. In
**Settings > Models > Manage keys**, save the keys for your chosen providers. With the default setup,
OpenAI handles hybrid answers and decisions, and Anthropic handles zoom and jobs. A key is kept in the macOS Keychain, given to the brain only as an
environment variable when the app starts it, and never shown again. A key already set in the environment
Jarvis was started with also works ("from the environment"). After a change, click **Restart my brain**.
With an ad hoc signature, macOS may ask once after each rebuild whether Jarvis may read its own
Keychain items: choose Always Allow.

Start the installed copy from Applications or with `open /Applications/Jarvis.app`. To try it without any account, use the
`fake` backend first:

```bash
defaults write dev.jarvis.app JarvisBackend fake
```

Settings saves your choices as defaults values (`JarvisBackend`, `JarvisControl`,
`JarvisControlApproval`, `JarvisEchoGuard`, `JarvisMemory`, `JarvisDayCap`, `JarvisAgreed`). The app also
reads these (`defaults delete dev.jarvis.app KEY` undoes one):

| Key | Default | Meaning |
|---|---|---|
| `JarvisBackend` | `local` | `--backend` of the brain |
| `JarvisBrainArguments` | none | More brain options, for example `defaults write dev.jarvis.app JarvisBrainArguments -array --write-root /path/to/project` |
| `JarvisRepository` | the folder it was built in | Where the repository is, if you move the app |
| `JarvisVoiceAGC` | `false` | Automatic gain control of Apple's voice processing. Off because it raises the echo left while nobody talks; `defaults write dev.jarvis.app JarvisVoiceAGC -bool true` turns it on. Logged at Start |
| `JarvisConsoleAtLaunch` | `false` | Opens the console when the app starts. For one start: `/Applications/Jarvis.app/Contents/MacOS/Jarvis -JarvisConsoleAtLaunch YES` |
| `JarvisPanelsInCaptures` | `false` | Lets the capsule and the console appear in screen captures and screenshots; by default they ask to be left out. Logged at launch (Console.app, category `panels`) |
| `JarvisPracticeAudio` | `false` | A session without audio devices, for checking the app on a Mac that has none: Start asks for no microphone and opens no device, a 440 Hz tone of 3 s, 2 s after Start, stands for speech, and Jarvis's voice is not played. Logged at Start (category `audio`). For one start: `/Applications/Jarvis.app/Contents/MacOS/Jarvis -JarvisPracticeAudio YES` |

The app uses the macOS default microphone and speakers; it has no device picker yet. Choose them in
**System Settings > Sound** (Input and Output) before you click **Start**.

**Logs.** The brain's own log, what it would print in a terminal, is in
`~/Library/Logs/Jarvis/brain.log` (this run) and `brain.previous.log` (the run before):
`tail -f ~/Library/Logs/Jarvis/brain.log`. The app's log is in Console.app, subsystem `dev.jarvis.app`.

**On your screen.** Jarvis is a capsule under the menu bar (under the camera notch when the Mac has
one), above every app and on every Space. It never takes the focus and never brings Jarvis to the
front, so a background job keeps running while you use the capsule. It shows one thing at a time:

| Capsule | When |
|---|---|
| Standby. Say something. | Jarvis waits for its name |
| Listening, with a live waveform | It hears you |
| One line of what Jarvis says, and a `space` key | It speaks; Space cuts it off |
| The app, the current step, the time, a stop button | A job runs ("Notes · Type 4 characters · 0:42") |
| The permission card | Jarvis asks: the brain's question, **Allow once**, **For this session** when the brain offers it, **No**, and the seconds left |
| A short line and one button | Stopped (**Resume**), at the cost cap (**Resume**, asked in the main window), not listening (**Start**), brain stopped (**Restart**), connection lost (**Reconnect**), a job asks you something (**Answer**: the question opens in the console) |

Changes between them take about 0.3 s; with Reduce Motion they cross-fade. VoiceOver announces each
state. The capsule and the console ask to be left out of screen captures, like Jarvis's pointer, unless
`JarvisPanelsInCaptures` is on.

**The main window** opens at launch. Select **Jarvis** in the menu bar to bring it back.
Click **Start session** or the orb to turn on the microphone. You can type a draft before starting.
**Plan my day**, **Brainstorm** and **Draft an email** put editable text in the message field.
Once the session is ready, press Return or click the arrow to send. Starting a session never sends a draft.

**The conversation** fills the main column after the first message. The orb moves up to show when
Jarvis is listening, thinking or speaking. It stays still with Reduce Motion. Use **Share**, the camera
button and **Memory** under the message field. **End session** closes the microphone, camera and screen
share. **STOP** or Esc twice stops speech, tools and jobs, and pauses uploads. **Resume** allows the
session to continue. Stopped jobs stay stopped.

Choose **History → New chat** on Mac or press **⌘N** even when the sidebar is closed. Jarvis asks
before ending the session and clearing the conversation, pictures, search and drafts. Finish or stop
any active job first. Click **Start session** when ready. This session skips
loading saved memories, including after wake. It keeps your files, settings, saved memories and spending
limits. Your usual memory settings still govern saving new facts and summaries.

**History** (⇧⌘H on Mac) lets you search titles and messages, reopen a chat, rename it or delete
it. The Mac and browser clients share the archive when they use the same state directory. Opening
a chat loads it locally. Starting a session in that chat sends up to ten recent text turns (up to
1,000 characters each) to your configured voice model for context. Images stay local unless you
attach them again. New chat leaves previous saved chats in History.

Jarvis stores up to 300 messages and the 12 most recent image previews per chat in
`~/.jarvis/chats/history.sqlite3`. The database uses owner-only file permissions and has no separate
encryption. Choose **History → Temporary chat** to skip the archive, saved memories and summaries.
Deleting a chat removes its messages and previews. Files you saved, facts, summaries, job audit
records and provider retention are separate.

**Talk from any app.** With Jarvis running, press ⌃⌥⌘J to start a voice session without switching
windows. During a session it wakes Jarvis or interrupts its reply. The mic stays open until you end the
session. ⌃⌥⌘. stops activity, including a job. Available shortcuts appear in Session details. For
hands-free startup, enable **Settings → General → Start listening on launch**. This is off by default.
Starting a session connects to the configured voice provider and can incur charges.

**Looking at the front app.** When Screen shows **On request**, start a voice session and ask
“What does this error mean?” Jarvis can take one look at the front window without a window picker.
If Jarvis is in front, it looks for the app behind it. Only ask for the entire display if you want
the whole screen included. The image goes to your voice model. This leaves no picture in chat or
Pictures. **Share live** is for continuous updates. This feature requires an image-capable voice,
Screen Recording permission and enabled drive or dry-run control. The app deny list still applies.
While Jarvis acts, **Live activity** shows its latest view and actions. Click a step to see where the
input went or expand the latest view to follow along. Stop job ends just that job.

**Pictures in chat.** Use the paperclip, paste an image or drop one onto the message field. Add a
question or send the picture by itself to ask what it shows. A voice with image support receives one
resized JPEG per message. You can remove the picture before sending. When you ask Jarvis to take a
screenshot, its preview appears in chat. “Send that screenshot again” reuses the last capture of the
current session. Open a picture to copy or save it, or use **Show in Finder** for the full-size screenshot.
Chat keeps the latest 12 previews. To share an older screenshot, attach it from `~/Pictures/Jarvis`.

**Find and copy.** Press ⌘F to search the displayed conversation. Return or ⌘G moves to the next
match, ⇧⌘G moves back, and Esc closes search. Select any passage to copy it, or use **Copy conversation**
in the header for the whole transcript. Search runs locally on the displayed messages. Copy places text on the system clipboard. The optional memory feature is separate.

**Session details** shows the model and voice in use, microphone and sharing status, today's usage
and shortcuts. The waveform button opens **Diagnostics** for round trip, playback buffer, underruns,
audio rates and frame counts. When a job runs, its progress and **Stop this job** appear at the top.
The scope shows where Jarvis is working in an app. You can review recent results, **Undo changes**
for the last eligible write job, or **Take back** an approval.

**The console** opens when you click the capsule. Answer a job's question here without switching
away from your current app. You can check sharing, see the scope, open Jarvis or Settings, and press
**STOP**. Click elsewhere or press Esc to close the console.

**The menu bar** offers **Jarvis**, **Settings…**, **Look for Updates…** and **Quit**. The updater
checks GitHub's `main`, lists new commits and asks before it pulls, installs changed dependencies,
builds and restarts. It stops if there are local changes.

**Settings** (⌘,) also opens at first launch. **General** covers permissions, the daily limit, memory
and shortcuts. **Voice** covers audio, **Models** includes API keys, **Using your apps** controls
mouse and keyboard access, and **Privacy** covers sharing and offline mode. Click **Done** to finish.
When a change requires a restart, the button reads **Save and restart**. This ends the current session.
**Try a dry run** saves with control jobs set to describe what they would do without clicking or typing.
Changes that restart the brain are locked during a job.

| Settings page | Choice | Launch options and behavior |
|---|---|---|
| Using your apps | **Off** (default) | `--no-control` disables app control |
| | **Dry run** | `--allow-control --control-mode dry-run` describes actions without clicking or typing |
| | **Background** | `--allow-control --control-mode background` works in one app with a separate pointer |
| | **My mouse** | `--allow-control --control-mode drive` uses your real pointer while you watch |
| | **Permission mode** | **Auto** (default) skips Jarvis approval prompts for enabled app and file actions. **Safe** asks for access and checks risky app steps |
| | **Ask before using an app** | In Safe mode, Background and My mouse accept `--control-approval session` or `each` |
| | **Task routing** | `--control-route auto`, `fast` or `agent` chooses who carries out a request independently of permissions |
| Voice | **Speakers** (default) | `--echo-guard auto` lets you talk over Jarvis |
| | **No talk-over** | `--echo-guard half-duplex` lets you interrupt with Space |
| | **Headset** | `--echo-guard off` passes microphone sound through |

The app's control choice takes precedence over the brain's settings file. Read and write folders stay
as set there. Keep control options out of `JarvisBrainArguments`. The app reports its output latency
to help the [echo guard](#loudspeakers-jarvis-hearing-itself) account for sound after a reply.

**Models** has five rows: **Speech to text**, **Text to speech**, **Agent**, **Decisions** and **Memory notes**. Each
says what it runs on now and opens to its models, **Local** (this Mac) or **Cloud**. Every row is a choice of its
own, for example gpt-realtime for speech and Jev for decisions. Only the two speech rows go together: a live voice
model hears and speaks, and the voice of this Mac needs both. The **Agent** is one model for all the long work: jobs
on files, many steps in apps, and small text on the screen. When its provider cannot do one of these (xAI cannot use
apps), that one stays on the model it had and the row says so. **Use** applies at once and is kept for the next start
(the app passes `--voice-from-app`, so its start flags lock nothing here). A model whose provider has no key asks for
the key first; it goes to the Keychain, Jarvis restarts and then uses the model. When something in use has no key, its
row and the main window say so. **Run Jarvis on** changes every row at once. A download shows its progress and a
**Cancel** button (what is here already stays, so a later download goes on from it).

Under **OpenRouter** a search field covers every model OpenRouter lists that can do the row's work: for the agent, those
that call tools and read images; for decisions, its decision models. The app reads that public list
(`https://openrouter.ai/api/v1/models`) when the row opens, without your key, and not in offline mode.

| Decisions run on | Key |
|---|---|
| `gpt-6-luna` on OpenAI's Decisions API (default) | `OPENAI_API_KEY` |
| `gemini-decision-2` on Google's Decisions API (not tested yet) | `GEMINI_API_KEY` |
| Jev, `typesafe/jev-1.14`, through OpenRouter | `OPENROUTER_API_KEY` |
| SelfJev on this Mac | none |

`PYTHONPATH=brain python scripts/check_decider.py openrouter:typesafe/jev-1.14` asks one of them live.

| Choice | Values | What the brain is started with |
|---|---|---|
| Voice provider | Hybrid by default, plus cloud and local options | `--backend local`, `openai`, `gemini`, `xai` or `fake` |
| Remember what you tell me | On or off | The brain's setting, or `--no-memory` |
| Daily limit | The configured limit, $2, $5, $10, $20 a day, or no limit | The brain's setting, or `--cap-day-usd` with the amount (0 for no limit) |

**The voice on this Mac and offline mode.** Choosing **This Mac** for voice starts the brain with
`--backend local --model apple-speech --speech-helper
<Jarvis.app>/Contents/Helpers/jarvis-speech`. The brain turns your speech into text through
`jarvis-speech`, a small program inside the app that uses Apple's speech recognition on this Mac
(SpeechAnalyzer on macOS 26 and later, else SFSpeechRecognizer with on-device recognition required),
answers with the talk model of its settings and speaks with the system voice. The helper never opens the
microphone (the brain hands it the audio), never downloads anything and never uses Apple's servers; it
writes no recognised text to its log. The Voice page shows whether Apple's speech model
for your language is on this Mac, with **Install Apple's speech model for ...** when it is not (Apple
downloads it once, on your click), and, before macOS 26, **Allow speech recognition**. The **Offline**
switch next to "What leaves your Mac" adds `--offline`: every model must then be on this Mac, and the
brain refuses connections to other computers; programs on this Mac are outside that rule. **Settings > Privacy** shows only what the brain reports in its settings message: the
model server on this Mac (Ollama, LM Studio or another, its version and model count, and the models it
refuses because they run elsewhere), whether Apple speech is ready or why not, the roles that cannot run
and why, and the brain's own lines on what leaves your Mac, with "nothing" only when the brain says so.
This needs a brain that knows `--backend local` and `--offline`; an older brain refuses to start
with them and says so. The brain refuses a speech helper that lies in a folder Jarvis may write, is a
link, or can be changed by others. Use `app/scripts/build-app.sh --install` when the repository is a write folder.

**Jarvis's cursor.** While a control job acts, a small blue pointer shows where; in background mode it
carries the brain's label ("click at 512, 300") and a dashed outline marks the target window. It takes
no clicks, never brings Jarvis to the front, asks to be left out of screen captures, and goes when the
job ends. With your mouse and keyboard it has no label, since that job takes full-screen screenshots.

**First launch: check in this order**

| # | Do | Expect | If not |
|---|---|---|---|
| 1 | Open the app with the `fake` backend | Settings opens. Click **Done**. The capsule under the menu bar says "Not listening." with **Start** | The capsule or the main window says why the brain did not start; `~/Library/Logs/Jarvis/brain.log` and Console.app (subsystem `dev.jarvis.app`) have the details |
| 2 | Click **Start** in the capsule | macOS asks for the microphone once; the capsule shows **Listening** with a waveform that follows your voice | Allow Jarvis in System Settings > Privacy & Security > Microphone |
| 3 | Speak, with the speakers on | A tone answers and the capsule shows its caption | If the tone comes back as your own speech, echo cancellation is not working: report it |
| 4 | Talk over the tone, then press Space while it plays | Each stops it at once | |
| 5 | Click the capsule, then **STOP**; click **Resume** in the capsule; try Esc twice and ⌃⌥⌘. from another app | Silence until Resume | |
| 6 | Click the capsule, then **Share a window** | The system picker offers single windows only; the console says which window Jarvis sees | |
| 7 | In the main window, click **Camera** | macOS asks for the camera once; a preview appears | Allow Jarvis under Camera |
| 8 | Quit Jarvis (⌘Q, or **Quit** in the menu bar) | The brain stops too: `pgrep -f "jarvis serve"` prints nothing | |
| 9 | Save the OpenAI and Anthropic keys (Settings > **Models > Manage keys**), select **Hybrid · Recommended**, restart Jarvis | The [first session](#a-good-first-session) works as in the page | The capsule, the main window or Console.app says which key is missing |

**Permissions after switching builds.** [macOS uses the app’s signing requirement](https://developer.apple.com/documentation/xcode/creating-distribution-signed-code-for-the-mac/)
to identify it for privacy permissions. A grant made to an ad hoc preview can appear enabled while
the installed app still lacks access. For Screen Recording, click **Allow…** in **Jarvis > Settings > General**.
This asks macOS for access from the running app. If a previous copy is still listed, remove that
entry in **System Settings > Privacy & Security > Screen & System Audio Recording**. Add
`/Applications/Jarvis.app` to the top list, enable it and reopen Jarvis. Use this copy for updates.

The brain runs as a child of the app, so for control jobs macOS asks about **Jarvis**, not your
terminal: give Screen Recording (dry run, background and drive) and Accessibility (background and drive)
to Jarvis. This is how
macOS treats a process an app starts, but it is **to verify on your Mac**: if a control job reports a
missing permission although Jarvis has it, look for a Python entry in the same lists.

Window sharing itself should need no Screen Recording permission: the system picker asks for consent
each time, and the zoom snapshot is the newest frame of that same stream (to verify on your Mac).

If Jarvis crashed or was force-quit, its brain may still run and hold the state folder; the next start
then says so. Quit the old brain with `pkill -f "jarvis serve"` and click **Restart** in the capsule.

### Not yet run on a real Mac

| What | How to check it |
|---|---|
| Echo on speakers, no headset (`auto`, then `half-duplex`) | Ask something with a long answer and stay quiet: the reply must end on its own, not "(interrupted)". Then talk over it: it must stop. After each reply, `brain.log` has the echo guard's line (frames held back, the echo level it learned) |
| Gain control off | Console.app, subsystem `dev.jarvis.app`, category `audio`: the Start line says `automatic gain control off`. Whether it lowers the echo is not measured |
| Interrupt | Space and the **Interrupt** button each cut a long answer; Esc twice still stops everything |
| The four control choices | Each restarts the brain; Off refuses a control job; Dry run says what it would do and touches nothing; Background and My mouse follow the approval setting |
| Jarvis's cursor | In the background: the blue pointer and the window outline follow the job in the target app while your own pointer stays free, and Jarvis never comes to the front. With my mouse and keyboard: the pointer sits where the real one clicks. On a second display: the pointer is on the right display |
| The capsule's place | Centred under the menu bar, or right under the camera notch, on the menu-bar screen; it follows a change of displays |
| Clicks around the capsule | A click just beside the capsule reaches the app under it; a click on the capsule opens the console; its buttons work at the first click while another app is in front |
| The capsule keeps a job running | During a background job in Calendar: click the capsule, change nothing, close the console with Esc: the job goes on (the app in front never changed) |
| Console closes | A click in another app, a click in a Jarvis window, or Esc closes it |
| The orb | In the main window it drifts in standby, glows with your voice while listening and ripples while Jarvis speaks; it stands still with Reduce Motion (System Settings > Accessibility > Display) |
| Brain log file | After Start, `~/Library/Logs/Jarvis/brain.log` grows with the brain's lines; after a restart of the brain, the earlier run is in `brain.previous.log` |
| Settings | Settings opens on first launch. Press `⌘,` to reopen it. **Save and restart** appears for changes that require a restart. Permission states follow System Settings within 2 s |
| The speech helper's permission | With the voice on this Mac on macOS 14 or 15: click **Allow speech recognition**, Start, speak. If the brain log says "Speech recognition is not allowed for Jarvis", the permission given to the app does not reach the helper it runs |
| Apple's speech model | On macOS 26: choose This Mac for voice, click **Install Apple's speech model for ...**, wait until it says the model is on this Mac, then Start and speak; the brain log shows `speech helper: ready (speech-analyzer, ...)` |
| Offline mode | Turn Offline on with every role on this Mac: Settings > Privacy shows the Offline mark and "What leaves your Mac: nothing (offline mode: ...)" from the brain |
| Kept out of screenshots | Take a screenshot (⇧⌘3) while the capsule and Jarvis's pointer show: neither should be in it. Not measured on recent macOS versions, where screen capture may ignore this request |

## Desktop app (macOS)

A desktop app replaces the Chrome page: one window and a menu-bar item. It starts the brain itself,
so there is no terminal and no URL. It is new: its echo, Interrupt, mouse-and-keyboard choices and
its own cursor **have not run on a real Mac yet**; the Chrome page keeps working. Details, decisions
and limits: [`desktop/README.md`](desktop/README.md).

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
| **Interrupt**, or Space while it speaks | Stops talking and listens, like speaking over it, but starts no new answer. Jobs and tools go on |
| Type in the text box or choose a prompt | Edit your draft before starting, then send with Enter once the session is ready |
| Paperclip, paste or drop | Attach a PNG, JPEG or WebP up to 32 MB. Open an image in the conversation to view or save it |
| **New chat** | Ends the session after confirmation, clears the conversation and drafts, and skips saved memories for the next session |
| Click **Copy conversation** | Copies the visible conversation to the clipboard. Use the browser’s Find command to search it |
| **STOP**, or Esc twice | Stops speech, tools and jobs. Nothing runs until **Resume** |
| Say "Jarvis, stop" (also "stop stop", "cancel everything") | Same as STOP |
| **Share window** | Sends a still image of that one window, at most about one every two seconds, only when it changed. Sharing the whole screen is refused |
| Ask about small text | Jarvis takes one sharp snapshot and the Zoom model reads it |
| **Camera** | Sends a still image from the camera now and then. Off by default and after every reload |
| Ask for something that needs your files | Starts a job (next section) |
| Stay quiet for 90 s | Jarvis goes to sleep; speak, click or press Space to wake it |

The header shows the session state and microphone activity. **Session details** lists active models,
setup warnings, usage and shortcuts. Expand **Diagnostics** for audio and connection statistics.

### Loudspeakers: Jarvis hearing itself

On loudspeakers the mic also hears Jarvis. The browser's echo canceller removes only part of that
sound. What is left can sound like you to the provider, and then Jarvis stops in the middle of its
own reply. The start flag `--echo-guard` chooses what the brain does about it:

| `--echo-guard` | For | While Jarvis speaks |
|---|---|---|
| `auto` (default) | Loudspeakers | Jarvis keeps listening, but mic sound gets through only when it is clearly louder than the echo of what Jarvis is saying. The guard learns how loud that echo is while Jarvis talks alone |
| `half-duplex` | Loudspeakers when `auto` is not enough | Jarvis does not listen at all. To stop it, click **Interrupt** or press Space in the page, or use **STOP** |
| `off` | A headset | Every sound from the mic gets through |

While Jarvis speaks, the guard also holds back "Jarvis, stop": always with `half-duplex`, and with
`auto` unless your voice is louder than the echo. **STOP** and Esc twice always work. While a
control job runs, `half-duplex` listens like `auto`, so a loud "Jarvis, stop" gets through.

With `auto`, your voice gets through only when it is about 6 dB louder in the mic than the echo
Jarvis can cause. In a simulation with Jarvis speaking at about -20 dBFS, a voice needed a peak of
about -34 dBFS when the canceller left the echo 30 dB under the played sound, about -25 dBFS at
20 dB, and about -15 dBFS at 10 dB. So with a canceller that removes 12 dB or less, you must speak
about as loud as Jarvis's own voice in the mic: use `half-duplex` and the Interrupt button instead.
At the start of a session the guard does not know the echo yet: for about the first second of
Jarvis's voice it holds back nearly everything. When a turn that began while Jarvis was speaking, in
sound the guard let through, turns out to be Jarvis's own words, or has no words, the guard learns
that the echo is louder than it thought. After the volume is turned up, Jarvis may cut itself a few
times until it has learned the new level.

With `auto` or `half-duplex`, the brain log has one line from the echo guard each time Jarvis stops
speaking (replies that follow each other share one line). With `auto` it says how many mic frames
were held back, the echo level it learned (how much quieter the echo is in the mic than Jarvis's
voice), the loudest sound it held back and the loudest it let through, and about how loud your
voice must be in the mic to get through now. With `half-duplex` it says how many frames were held
back.

A headset removes the problem: no echo reaches the mic, and `off` lets every word through.

## Native Mac tools, MCP and verification

[Jarvis workflows](docs/assistant-workflows.md) covers voice undo, focused notifications, parallel file agents, persistent project checkpoints and teaching browser forms by demonstration.

See [Personal assistance](docs/personal-assistant.md) for voice corrections, daily briefings, cross-source search, persistent research missions, coding, screen diagnosis, meeting summaries and translation.

After the quick start, try both integrations with a local scratchpad. No third-party MCP account is needed.

```bash
.venv/bin/python -m pip install 'mcp==1.30.0'
scripts/jarvis-mcp-demo.sh --allow-macos
```

Ask “Use the demo MCP server to put blue under the key color and verify it.” Approve the
card to write the value and read it back. Then ask “Read back the color key.” The demo keeps
values in a temporary database until the launcher exits.

For native tools alone run `scripts/jarvis-local.sh --allow-macos`. Try “What’s my output volume?”
or “Open Calculator and check that it’s in front.” Jarvis can also set volume or mute,
read or replace clipboard text, list Apple Shortcuts and run an installed Shortcut by exact name
with optional text input. The status tool reads the front app ID and audio settings directly.
Changes, clipboard access and Shortcut access each require a click, even in Auto mode.
A Shortcut can perform arbitrary work with your permissions. Only approve ones you trust.

### Workspace workflows

With the MCP dependency above installed, start the workspace launcher from the repo root.

```bash
.venv/bin/python scripts/jarvis-workspace.py --allow-browser --allow-macos --proactive
```

All three flags are optional. The launcher starts the local brain with a temporary MCP configuration.
It enables public GitHub repository metadata, OpenAI documentation search and private local text
notes under `~/.jarvis/notes`. Notes persist across restarts. Saving an existing name replaces its text.
Try “Save a local note called city containing Lisbon” and then “Copy my city note to a note named trip.”
Check the exact arguments before clicking. The voice model receives approved results, including private
snippets. Service tokens stay in the process environment and are never part of the generated config.

| Optional environment variable | Enabled reads |
|---|---|
| `JARVIS_GITHUB_TOKEN` | Repository metadata visible to the token |
| `JARVIS_GOOGLE_TOKEN` | Gmail search, upcoming primary calendar events and Drive file names |
| `JARVIS_SLACK_TOKEN` | Recent messages by accessible channel ID |
| `JARVIS_NOTION_TOKEN` | Page titles shared with the integration |

Supply access tokens through your local environment before starting Jarvis. Grant only the read
permissions needed. For Google, use Gmail read-only, Calendar events read-only and Drive metadata
read-only scopes as needed. The launcher advertises all three when a Google token is present.
Unscoped or expired tokens can fail. Refresh them outside Jarvis and restart. These service tools
cannot send messages or edit remote data. The separate browser and native tools retain their own permissions.

With MCP enabled, `run_workflow` accepts up to eight steps. Independent MCP reads can share a
single approval for groups of up to three. Changes still require individual approval and readback.
A failed step or unmet condition stops the remaining plan. Completed changes are not rolled back.
Voice STOP cancels pending work but cannot undo a request already sent. For operator configuration,
`inputs` and `outputs` optionally describe field names to the model. Reserve `workspace: true`
for the bundled server, which uses the transcript to check note names and repository paths.
See the [50-scenario voice report](docs/bench-workflows.md) for examples, limitations and reproduction.

### Memory and background lookups

Use the workspace launcher above with memory enabled. Try “Remember that Sam owns project
Harbor,” then “Search memory for Harbor.” Search ranks matching words in current facts and
retained summaries, with newer entries first for ties. The memory panel can remove a fact.

“In the background check Gmail and Drive for Harbor” starts approved, read-only lookups.
Up to three can run while you talk. Ask “Which lookups are running?” or “Cancel lookup one.”
Results appear in the session and are queued for speech. STOP and session close cancel active jobs.

“Save a pending lookup for later to read the local note called city” saves a small checkpoint
in memory after approval. “Resume my pending lookup” requests a fresh approval, even after
restart. A delivered result consumes the checkpoint. Interrupted live jobs are not automatically
saved. Job recovery covers explicitly deferred single reads, never replaying writes. Check every
approval card for the correct destination and content, particularly for unusual spoken names.

See the [Qwen3-TTS comparison](docs/bench-qwen-voice.md), [earlier Samantha comparison](docs/bench-voice-profiles.md), [speech recognition and tool-use benchmark](docs/bench-speech.md), [routing replay](docs/bench-routing.md) and [original 100-command voice benchmark](docs/bench-century.md) for coverage and known failures.

### Connecting your MCP servers

Start with `scripts/jarvis-local.sh --mcp-config ~/.jarvis/mcp.json`. Add `--allow-macos`,
`--allow-browser` or `--proactive` independently. Native and MCP tools are disabled by default,
in offline mode and in temporary chats. Restart after editing the config. Use a regular file up
to 64 KiB. You must own the file and its folder and neither may be writable by other users.

This example illustrates two transports. Replace the program, URL and tool names with your own.
Keep only the servers and tools you want to expose.

```json
{
  "mcpServers": {
    "local": {
      "command": "/absolute/path/to/server",
      "args": ["--stdio"],
      "env": ["LOCAL_SERVICE_TOKEN"],
      "tools": ["put", "get"],
      "read_only": ["get"],
      "verify": {
        "put": {"read": "get", "args": ["key"], "field": "value", "equals": "value"}
      }
    },
    "remote": {
      "url": "https://example.com/mcp",
      "bearer_env": "REMOTE_SERVICE_TOKEN",
      "tools": ["search"]
    }
  }
}
```

Jarvis opens a new stdio or HTTPS Streamable HTTP session per request. Discovery can start
the configured executable or contact the endpoint without another prompt. Local programs
run as your user outside Jarvis’s file restrictions. Use trusted servers and reference credentials
by environment variable name. Keep secrets out of arguments. Each tool call shows the arguments
and any verification read on a click-only card. Output may reach the voice provider.

Declare trusted lookup tools in `read_only` so Jarvis can report their results directly.
This declaration leaves click approval in place and does not enforce server behavior.

A `verify` rule calls the named read tool once in the same session. Choose a read-only tool.
Jarvis forwards the listed argument keys, then compares a top-level field in the structured
response with the original argument named by `equals`. The value and JSON type must match.

### Faster spoken commands

With `gpt-realtime-2.1-mini`, enabling browser, native Mac or MCP tools selects a 260 ms
end-of-speech pause unless you choose your own turn settings. In regular chats with those
tools, Jarvis uses minimal reasoning effort for the session, requests direct answers and
skips audio and transcripts explicitly tagged as commentary. Approval cards and result
checks remain in place. If you pause while speaking, use `--turn-detection semantic_vad`
to wait for a complete thought or set a longer pause with `--vad-silence-ms 500`.

When a field or checkbox has a unique accessible name, Jarvis can use that name directly.
It checks that the same control is still present after approval. An already-correct checkbox
requires no click.

See the [live voice benchmark](docs/bench-integrations-voice.md) for measured results and replay instructions.

### Understanding an action result

`verification.status` reports `verified`, `mismatch` or `unknown`. The accompanying check says
what Jarvis observed. Examples include foreground app, volume, exact clipboard text, browser
fields, checkbox changes, expected URL or text, file existence, chess position and saved schedules.
Live app controls distinguish direct checks from visual estimates. An ordinary click without an
expected effect, a Shortcut exit or an MCP call without readback leaves the effect unknown.

For results with a `verification_id`, `verify_action` repeats only the observation. The last 24
checks are available for up to two minutes. A page change or a new snapshot can invalidate an
element. STOP clears checks and cancels pending work. It cannot undo an action already sent or
guarantee that a remote service or Shortcut stops.

## Browser automation and proactive tasks

After the quick start, install the optional browser dependency once and launch with both flags.

```bash
.venv/bin/python -m pip install 'playwright==1.66.1'
.venv/bin/python -m playwright install chromium
scripts/jarvis-local.sh --allow-browser --proactive
```

Either flag works on its own. Page watches need both. These are startup options. Use the
regular chat, since temporary chats hide both features.

| Try saying | What happens |
|---|---|
| “Open https://example.com and read the main heading.” | Approve opening a tab in a separate Chromium window. Jarvie can list tabs, inspect controls, extract text, fill fields, click, wait for text and download files. |
| “Remind me to call Alex in 20 minutes.” | Approve a one-time reminder. You can also give a date and time, a daily local time, or a repeating interval of at least one minute. |
| “Every day at 8, summarize the notes in my project folder.” | With a configured read worker, Jarvie runs a read-only job against your allowed folders and reports the result in the task panel. |
| “Check this public product page every 15 minutes and alert me when it says In stock.” | Jarvie checks in a fresh signed-out browser context. Watches can also detect text changes or a single price below a threshold using a specific CSS selector. Use decimal points for prices. The first match ends the watch. |
| “List my scheduled tasks” or “Cancel my daily summary.” | Jarvie can look up the saved IDs and cancel future runs. Use STOP for work already in progress. |

Browser content and URLs may reach the voice provider. Use trusted sites. Navigation requests,
clicks, fills, downloads and new schedules require a click on an approval card even in Auto mode.
Websites can still redirect, run scripts and load other resources. Sign in yourself in the separate
window. Avoid putting secrets in requests, URLs or schedules. STOP and ending the chat close that
browser. Downloads remain under `~/.jarvis/downloads` and schedules are stored in
`~/.jarvis/schedules.json` unless you set `--state-dir`. Offline mode disables browsing and polling.

### Ambient project watches on macOS

Start with `scripts/jarvis-local.sh --proactive`, memory enabled, a decision model configured
and macOS Accessibility access. Use a regular chat. Try “Watch Safari for Atlas blockers and
completions for ten minutes.” The approval card identifies the app, project, alert preference
and duration. A new approval replaces the current watch. Neither browser automation nor mouse
control is required.

Jarvie reads the approved process's main window title locally roughly three times a second.
For example, “Atlas build running” followed by “Atlas build failed” can generate an alert.
It recognizes a limited English vocabulary for builds, tests, deployments, transfers, jobs,
exports, renders, pipelines, syncs and backups. This includes changes to the active tab in a
background browser. Private tabs in that window are in scope too. A title can be misleading.
An alert reports a title change and never authorizes an action.

- Ask “What happened to Atlas?” to retrieve up to 12 recent observations. The local file
  `memory/activity.jsonl` under the state directory keeps the last 500 changes across projects,
  including project, bundle ID, activity, state and UTC time. No raw titles or screenshots are saved by the watch.
- The decision model receives the goal, activity, current state and up to six prior states.
  Alerts and requested history can reach the voice provider and ordinary chat history.
  Ask “Forget the observed activity for Atlas” and approve deletion to clear the local project
  records and stop its watch. This leaves chat transcripts, summaries and explicit facts intact.
- Ask “What are you watching?” or “Stop watching.” STOP, ending the session, screen lock
  detected by the watcher or quitting the target app ends observation. Watches expire after
  30 minutes by default, at most two hours. They never resume automatically.
- Startup state, repeats and unrelated changes stay quiet. The watch makes up to 30 decisions
  per approval. It suppresses repeat alerts for the same activity and state for 30 seconds,
  waits up to 15 seconds for an idle moment and rechecks the title before delivery.
  Standby gets a transcript only. Offline, fresh and temporary chats disable project watches.

See the [live benchmark](docs/bench-ambient.md) for scope, timing and reproduction steps.

### Background missions and project relationships

On macOS, start `scripts/jarvis-local.sh --proactive` with memory enabled, OpenAI
configured for decisions, an OpenAI API key and the OpenAI Python dependency. Use a
regular chat with Accessibility and Screen Recording granted. Fresh, temporary and
offline sessions disable these tools.

1. Say “For Orion, remember that Orion is assigned to the Exhibits team.” Then say
   “For Orion, remember that Nora coordinates Exhibits.” Check the subject, relation
   and target on each approval card. Use consistent names for connected entities.
2. Use two different apps whose main window titles both include Orion. Put an
   `Orion:` prefix on each short line to include. Keep both windows on screen.
3. Ask “Start a background mission for Orion using TextEdit and Safari. Prepare a
   shipment handoff with the coordinator, deadline and next action.”
4. Check the objective and bundle IDs before approving. Continue talking while the
   mission runs. Ask for mission status or sources, cancel the mission, or press STOP.

Jarvie can produce a short brief, comparison, plan or draft. One mission runs at a
time. Two workers read approved window content and a third finds relationships up
to two steps from the project. The planner and workers use the decision model.
OpenAI `gpt-4.1-mini` helps plan calculations and writes the answer.
Jarvie handles short factual plans, simple clock calculations and itemized
dollar budgets locally. It checks ambiguous project labels before approval.
It checks quantities and meaning before delivery. If a draft fails verification,
the writer can make one focused edit, which Jarvie checks again. Jarvie reads the windows and graph again
and requests a consistency check before reporting. These checks can miss errors.
Review the result before acting. Missions do not send messages or change app data.

Screenshots stay in memory on the Mac. Approved lines, the goal and linked records
go to OpenAI. The answer and requested evidence can enter chat history. Decision
and writing calls incur provider charges that are not included in the live voice
cost estimate. A mission times out after 30 seconds of background work.

Relationships live in `memory/relationships.jsonl` under the state directory.
The file holds up to 500 approved links. Ask “Who is connected to Exhibits in
Orion?” or “Forget the relationships for Exhibits in Orion.” Omitting the entity
on an approved deletion clears all links for that project. This leaves transcripts,
summaries and observed activity unchanged. See the [mission reliability benchmark](docs/bench-mission-five.md),
[selective planning and verification benchmark](docs/bench-mission-select.md),
[50-mission planning benchmark](docs/bench-mission-fifty.md), [voice, verification and arithmetic benchmark](docs/bench-mission-three.md), [capture comparison](docs/bench-mission-capture.md), [30-mission comparison](docs/bench-missions-ab.md)
and [earlier mission benchmark](docs/bench-missions.md).

### Visual suggestions across two apps

Use the same startup settings plus macOS Screen Recording permission. Put the project
name in both main window titles and mark individual visible lines with that name.
For example, in TextEdit use `Orion: Team meeting at 3 pm`. In a separate app, an update
like `Orion: Interview moved to 3 pm` can trigger a suggestion to compare times.

1. Ask “Visually watch TextEdit for my Orion plans and Chrome for Orion updates.”
2. Check the two bundle IDs and approve the visual watch. The current view is a silent
   baseline. Jarvie compares subsequent changes when both windows have marked text.
3. Ask “Search Orion activity for my interview” to retrieve a matching update in a
   later chat. “Forget the observed activity for Orion” removes both kinds of local records.

Only one watch runs at a time. A paired watch lasts 15 minutes by default, at most one
hour. Jarvie captures the two approved windows in memory, including any private content
in those windows. It checks window identity and Accessibility titles, reads English text
locally with Apple Vision, and skips OCR on unchanged frames. Only short marked lines
(up to three per window) are selected. Keep sensitive information out of these windows.
OCR and secret filtering can make mistakes. Changing to an unrelated title, locking the
screen or losing a window ends the watch when detected.

The selected text goes to the decision model and the local activity file. No screen image
is saved or sent by this watcher. Search ranks saved updates by meaning. With OpenAI and
embedding consent on all project rows, it sends the query and uncached updates to
`text-embedding-3-small`. Otherwise it ranks on the Mac. The decision model chooses a
match from the shortlist and the voice provider can see recalled records. Search is fallible.
Suggestions use fixed wording for timing conflicts, changed plans, requests and pickups.
They never trigger actions. A watch allows 30 decisions and at most one alert per 15 seconds.
Use STOP to end it. See the [everyday workflow benchmark](docs/bench-everyday.md).

Schedules run while a client is connected and a regular chat is live or in standby. Reminders appear
in chat and go to the voice model for announcement when live. Standby stays quiet. STOP, spending
caps and disconnection pause dispatch. After restarting with the same flags, start a regular chat
to resume. An overdue repeating schedule runs once, then returns to its cadence. A busy read worker
retries when free. Watches default to five-minute checks and retry on errors. A watch can miss a
transient change between checks or while paused.

## Chess lab

Click **Chess lab** beside Memory in the Jarvis web client. The board lives at
`/chess/index.html` on the brain’s port. To play without a voice provider, run
`python3 scripts/chess_local.py` and open [Jarvis Chess](http://127.0.0.1:8792/chess/index.html).
This standalone server only serves the chess files on loopback. Ctrl-C stops a foreground run.
For a session launched with `launchctl submit -l local.jarvis.chess`, use
`launchctl remove local.jarvis.chess` to stop it.

**Play** offers a casual local computer opponent or two people sharing the board.
Click the source and destination or drag a piece. The game supports castling, en passant,
promotion, checkmate, draws, undo, flipping the board and copying the move record as PGN.

**Evaluate** checks eight scenarios. To test macOS controls, leave the board visible in the
target browser and use a Jarvis session with app control enabled. To test browser automation,
start `scripts/jarvis-local.sh --allow-browser` and ask Jarvis to open Jarvis Chess at
`http://127.0.0.1:8792/chess/index.html`. Approve the request and use that new Chromium window.
The browser tool serves the bundled game directly in that tab. Other local sites stay blocked.
In the approved chess tab, Jarvis can inspect legal moves and play a requested line using
`chess_move`. The approval card lists the exact moves in order. One confirmation covers that
line. Jarvis checks each resulting position before continuing. The tool only works on the bundled
board opened by Jarvis. Other websites still use the usual browser controls.
See the [live voice evaluation](docs/bench-chess-voice.md) for results and repeatable commands.

1. Choose a scenario and click **Start test** immediately before giving Jarvis the displayed prompt.
   Timing otherwise begins at the first square click. The game itself has no microphone access.
2. Check the result. The first wrong or illegal move ends an attempt. Use **End as incomplete**
   if Jarvis stops responding. Click **Retry scenario** to repeat or **Next scenario** to continue.
3. **Export results** saves JSON with each prompt, expected and actual coordinate moves, initial and
   final positions (FEN), orientation, timed square clicks and elapsed milliseconds. The score uses
   the latest attempt per scenario. Manual and automated moves count equally. Elapsed time includes
   speech and approval delays. For comparisons, keep the input method and permission mode consistent.
4. Export before STOP or closing Jarvis’s disposable browser. Results stay in the current browser’s
   local storage for that origin. **Clear run** removes them after confirmation.

The rules engine in `web/chess/rules.js` is chess.js 1.4.0 (BSD-2-Clause, see
[license](web/chess/LICENSE.chess-js)). No package installation or external web requests are needed to play.

## Settings

Open **Settings** in the browser to choose a provider and model for each role.

| Role | What it does | Default |
|---|---|---|
| Voice | Hears you and speaks | Local `qwen3-asr-0.6b` and `qwen3-tts:Ryan` |
| Zoom (look closely) | Reads small text on a window you share | Claude Haiku 5.5 |
| Jobs (read and write files) | Reads your files and, if you allow it, changes them | Claude Sonnet 5.5 |
| Control (mouse and keyboard) | Control jobs (off until you allow them) | Claude Sonnet 5.5 |
| Decisions | Makes quick checks while Jarvis works in apps | OpenAI `gpt-6-luna` |
| Memory summaries | Writes the short summary of each conversation | Claude Haiku 5.5 |
| Talk | Generates replies for local speech | OpenAI `gpt-6-luna` |

The box **What leaves your Mac** at the top of the settings says, in plain words, what the settings
in force send to which company, or, when nothing leaves, which programs on this Mac Jarvis connects
to. The section **On this Mac** shows the local model server Jarvis found and holds offline mode and
the addresses of the programs on this Mac: see [Run everything on this Mac](#run-everything-on-this-mac).

**Session details** shows which roles are running. With the test voice, missing keys for optional
providers appear here so you can try the conversation without filling in the settings form.

### Quick setups

| Button | Voice | Everything else | Keys |
|---|---|---|---|
| **Hybrid · Recommended** | Qwen3 speech and GPT-6 Luna | Unchanged | OpenAI for replies |
| Cloud voice | GPT Realtime 2.1 Mini and Marin | Unchanged | OpenAI for voice |
| Local voice | Qwen3 speech and Qwen3.5-4B | Unchanged | None for voice |
| OpenAI + Claude | OpenAI | Claude with OpenAI decisions | OpenAI and Anthropic |
| All OpenAI | OpenAI | OpenAI | One |
| All Google | Gemini Live | Gemini | One |
| All xAI | Grok Voice | Grok, except Control (xAI cannot run control jobs; Control stays as it is) | One |
| OpenRouter | OpenAI (OpenRouter has no live voice) | OpenRouter, Claude models by default | Two: OpenAI and OpenRouter |
| All on this Mac | Qwen3 speech and Qwen3.5-4B | Local models with offline mode on | None |

Voice profiles change voice settings and turn offline mode off. Other roles keep their existing choices. **All on this Mac** switches every role to local inference and enables offline mode.

### Tested or not

The [voice benchmarks](docs/bench-qwen-voice.md) cover the three voice profiles. Separate tests cover OpenAI Realtime 2.1, Claude Haiku 5.5 for zoom and Claude Sonnet 5.5 for read jobs. You can
also type a model id that is not in a list ("Other model..."); it is not tested, and if Jarvis has no
price for it its calls are not counted in the spending caps.

### Providers per role

| Provider | Voice | Zoom | Jobs | Control | Memory | Key | Package |
|---|---|---|---|---|---|---|---|
| Anthropic (Claude) | no | **tested** (Haiku 5.5) | **tested**, read jobs only (Sonnet 5.5) | not tested yet | not tested yet | `ANTHROPIC_API_KEY` | `anthropic==2.3.0` |
| OpenAI | **tested** (Realtime 2.1 and 2.1 Mini) | not tested yet | not tested yet | not tested yet | not tested yet | `OPENAI_API_KEY` | `openai==3.42.1` |
| Google (Gemini) | not tested yet | not tested yet | not tested yet | not tested yet | not tested yet | `GEMINI_API_KEY` or `GOOGLE_API_KEY` | `google-genai==3.9.0` |
| xAI (Grok) | not tested yet | not tested yet | not tested yet | **not available** | not tested yet | `XAI_API_KEY` | `openai==3.42.1` (none for the voice) |
| OpenRouter | no | not tested yet | not tested yet | not tested yet | not tested yet | `OPENROUTER_API_KEY` | `openai==3.42.1` |
| On this Mac (MLX, Ollama, LM Studio) | **tested** with Qwen3-ASR and Qwen3-TTS Ryan | not tested yet | not tested yet | not tested yet | not tested yet | none | `mlx-audio` for Qwen3 speech |

The Talk role defaults to OpenAI GPT-6 Luna in Hybrid, with [adaptive routing](docs/bench-adaptive-voice.md), and Qwen3.5-4B in Local voice.

`requirements.txt` installs `openai` and `anthropic`. For Google choices also run
`.venv/bin/pip install google-genai==3.9.0`.

### Keys

The block **Keys needed for this setup** lists each provider your choices use: `ready`,
`key not found`, or `package missing` with the command that installs it. Models on this Mac say
`no key needed`. Keys are never entered in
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
  commands, control jobs, a control mode that does more (dry run, then background, then drive) or a
  new app for them, a higher or removed spending cap, a model with no price, memory turned on, or
  data (what you say, files, window images, screenshots, summaries) going to another company;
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
  access is off until the folder is back. Jarvis writes `settings.json` as version 2 at the next
  Apply; an older Jarvis cannot read it.
- A start flag wins over the file, and the file wins over the default. A setting given by a flag is
  locked on the screen, with the saved value shown under it; a flag value is never saved.
- Access is two groups. Folders: `--read-root`, `--write-root` and `--worker-network` set the read
  folders, the write folders and the network. Control: `--allow-control`, `--no-control`,
  `--control-mode` and `--control-allow-app` set control jobs, their mode and their apps. If you give
  any flag of a group, that whole group comes from the flags and the defaults, not from the file,
  and is locked. So `--allow-control` alone always means a dry run with no extra apps. The other
  group still comes from the file, and you can change it on the screen. One log line at start says
  where each group came from.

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
| Can do | List, read and search files | Also create and edit files and run commands | Dry run (default): see the whole screen and show what it would click and type. Background: see one app's window and click and type there with Jarvis's own cursor. Drive: see the whole screen and really click and type |
| Where | Folders Jarvis may read (default: your home folder) | Only folders Jarvis may change | The whole Mac; in background mode one app |
| Your consent | None (reading only) | [Safe or Auto](#approvals-fewer-allow-clicks) for enabled write folders | [Safe or Auto](#approvals-fewer-allow-clicks) for the selected control mode |
| Protection | Hidden folders, credential folders and secret-looking files are refused; secrets in results are masked | Every command runs in an OS sandbox: no network, no access outside the folders. An undo snapshot is taken first | Refused in terminals, password managers and system settings; no typing into password fields; dry-run and drive jobs stop when you move the mouse, a background job with STOP or "Jarvis, stop" |
| Undo | Nothing to undo | Yes: one button, or `jarvis undo` | **No** |
| On by default | Yes | No: needs a folder Jarvis may change | No: needs control allowed; real input also needs background or drive mode |

Each of these is set in **Settings > Access and limits**, or with the start flags shown below (a
flag locks the setting on the screen).

Only a click answers the Allow card. Nothing a model says, and no text on the screen or in a file,
can answer it. No answer within 60 seconds means no.

### Approvals: fewer Allow clicks

On Mac, click **Auto ▾** or **Safe ▾** next to Memory below the message box. Jarvis saves the
choice and briefly reconnects in the same chat. You can switch while paused. If an action is
running, finish or stop it first. You can also choose **Settings → Using your apps → Permission mode**.
**Task routing** only decides whether the voice or a separate worker handles the request.

- **Safe** asks the first time you need access. Choose **Allow once** or **For this session**
  when offered. **My mouse** can cover the whole session. **Background** asks separately for
  each app. You can also choose **Every job**. Write jobs ask each time by default.
- Safe checks risky app steps such as sending a message or deleting an event even after
  session approval. Answer a spoken question with “yes” for that specific step. A longer
  job can pause for a single **Allow once** click. Declining or letting the card expire
  cancels the step. **New chat**, **STOP** and a restart clear session approvals.
- **Auto** skips Jarvis approval prompts for enabled app actions, file changes and commands,
  including sending and deleting. A misheard request or misleading text on screen could cause
  unwanted changes. App actions have no built-in undo. **Take back** restores per-job prompts
  for that access until the brain restarts. To keep asking after a restart, switch to **Safe**.

Neither mode grants macOS permissions, enables app control, adds write folders or turns a dry
run into real input. The app deny list, command sandbox, spending limits, **STOP** and “Jarvis,
stop” still apply. Starting a job requires recent user input. App control also requires the
client, microphone and live connection to be available.

For a command-line launch use `--permission-mode auto` (default) or `--permission-mode safe`.
In Safe mode `--control-approval session` and `--write-approval session` offer session approval
for the corresponding scope. Safe asks for each job by default. If you supply an older
approval flag without a permission mode, Jarvis respects that flag, including `never` for
writes and dry runs. These options do
not change `settings.json`.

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
- On macOS the sandbox sets `DEVELOPER_DIR` to the standalone Command Line Tools when installed.
  This keeps `make` and `python3` working when Xcode is selected for the rest of the Mac.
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

A control job has three modes. The safe one is the default.

In live control, Jarvis can act on a verified element while the voice model waits for its next image.
It matches labels, roles, named groups and positions locally, then asks the decision model about ambiguous
targets. It rejects raw coordinates while the voice image is behind. ScreenCaptureKit makes control JPEGs
in memory on supported Macs. For offscreen windows Jarvis goes directly to the system capture tool
with the approved window ID. It also uses system tools if ScreenCaptureKit is unavailable.
Jarvis checks the bound process and window again after capture, retries once if the same window
moved and discards frames from a replaced window.
Jarvis checks for a stable change in the original window on supported toggles, menus, Calculator
keys and Preview PDF zoom controls. A verified single click can be acknowledged without another press.
After submitting the last click of an explicit app-scoped request, Jarvis also blocks an uncertain repeat.
In automatic mode, explicit low-risk clicks can skip the routing model. Jarvis still checks risk before
acting. It can read the approved app's controls during the first capture and refresh an idle job's
controls when speech begins.
For simple app-scoped requests, Jarvis checks the tool call against the original app, label, step
order and position. It refuses conflicting element numbers, rechecks the target after the risk decision
and retries a missing accessibility reading once. The background driver briefly reuses the window filter
while capturing fresh pixels for every frame.

For speech, Jarvis can resolve a missing single-word label to a uniquely pronounced match on
a low-risk checkbox with a readable state. If speech drops a word ending on a checkbox name,
the decision model can accept or reject a unique related label. Typed requests keep their labels.
For a hidden Finder window, Jarvis can distinguish the desktop from a real obstruction and
check the menu at the requested point in that window's toolbar.

Jarvis checks earlier toggles during a sequence and watches for other switches turning on.
For a two-step TextEdit request, Jarvis checks the selection and first setting again before step two.
If the second formatting change undoes the first, it can restore the requested setting
once after verifying the same window, selection and controls. It skips this repair when the
request explicitly limits presses. The OpenAI realtime voice can read a short acknowledgment
built from verified effects without calling another tool.
When pixels change but a toggle remains unconfirmed, the decision model can request another
Accessibility check. Verification still requires stable readings in the original window.
For Finder toolbar menus, Jarvis waits briefly for physical input to pause and checks
the original button even if a menu item now covers it. In TextEdit, an unordered request
to toggle italic and underline can start with underline to preserve both settings.
An explicit sequence keeps its requested order and may still need a repair.
See the [Finder and TextEdit comparison](docs/bench-menu-format.md),
[reliability comparison](docs/bench-reliability.md),
[previous three-pass comparison](docs/bench-repeated-clicks.md),
[150-command strict benchmark](docs/bench-strict-clicks.md),
[sequential accuracy benchmark](docs/bench-accuracy.md),
[capture and position comparison](docs/bench-capture-position.md),
[previous 100-command comparison](docs/bench-100-commands.md), [verification trials](docs/bench-verified-clicks.md)
and [local timing tests](docs/bench-live-clicks.md).

| | Dry run (default) | Drive | Background |
|---|---|---|---|
| Start with | `--allow-control` | `--allow-control --control-mode drive` | `--allow-control --control-mode background` |
| Sees | The whole screen | The whole screen | **One app's front window only**, also where another window covers it |
| Clicks and types | **Never.** The dry-run driver has no access to the code that posts mouse and keyboard events | Yes, with your real pointer and keyboard | Yes, inside that one app, with **Jarvis's own cursor**: your pointer and keyboard stay yours |
| What you see | Steps such as "would click at 512, 300" and "would type 12 characters", and a result that ends "(dry run: nothing was clicked or typed)" | The real actions | The app changing in the background, and a line saying where Jarvis acts |
| macOS permission | Screen Recording | Screen Recording and Accessibility | Screen Recording and Accessibility |
| First access in Safe mode | **Allow dry run** | **Allow control** or a session grant | **Allow** for the named app or a session grant |
| How to stop | Move the mouse, say "Jarvis, stop", or click STOP | The same | Say "Jarvis, stop" or click STOP (moving the mouse is yours now; while Jarvis speaks, use STOP) |

The mode is also a choice in **Settings > Access and limits**: Dry run, Background or Drive. A change
to a mode that does more asks you to confirm first.

A dry run sees only the screen as it is now. Steps that depend on an earlier step (a menu that
opens, a page that loads) are a plan, and Jarvis says which ones it could not verify.

> **Read this before drive mode.** A drive job is **not sandboxed**. It can do what you can do with
> the mouse and the keyboard, and it cannot be undone. It has never been run on a real screen. Try a
> dry run of the same request first, keep the first drive jobs harmless, and watch them.
>
> In a dry run and in drive mode, screenshots of your whole screen go to the provider of the Control
> role while the job runs (Anthropic by default). The Allow card names it. Control jobs cannot run on
> xAI.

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

**Background mode**

The job works in **one app**: the app you name ("in Notes, add milk to the shopping list"), or the
app in front when you ask. Jarvis chooses it before you are asked, shows it on the Allow card, and
never acts in another app during the job. An app on the deny list is refused before anything waits.
An app that is not running is opened without coming to the front, once you allow the job.

How it acts, in this order:

1. **Accessibility first.** A click finds the element under the point in that app and presses it,
   or puts the focus in a text field. Typing inserts the text at the app's caret.
2. **Events to that app second.** What accessibility cannot do (double clicks, drags, scrolls, keys,
   and clicks on elements that cannot be pressed) is sent as mouse and keyboard events to that app's
   process alone. Nothing goes through the system's event stream, so your pointer does not move and
   your typing does not go to the app.
3. **Never your pointer.** When the app does not react, the job stops and says so. It never falls
   back to drive mode by itself.

Jarvis acts in the app **only while it is not in front**: when you switch to it, Jarvis waits, so
your typing and Jarvis's never mix. Ask, then keep working in another app. It does not drag or
right-click in the background (a drag follows your own pointer; a context menu can take your
keyboard), and it types only into a field it can identify as a plain text field of that app.

The job stops by itself when an app comes to the front while Jarvis acts (so your typing never goes
somewhere you did not expect), when the app quits, and when the window looked exactly the same after
three tries in a row ("the app did not react to background input").

> **Read this before background mode.** It has never run on a real screen. Which apps accept input
> this way (native apps, browsers, Electron apps) is not known until you try: run the self-test below
> on your Mac first. Like drive mode, it is not sandboxed and cannot be undone inside the app.
> Screenshots of that one window go to the provider of the Control role while the job runs
> (Anthropic by default); the Allow card names it.

1. Grant **Screen Recording** and **Accessibility** to your terminal app, and restart the terminal.
2. Open **TextEdit**, make a new empty document, click into it, then switch back to the terminal.
3. Run the self-test. It acts only in TextEdit and says in plain words what works: capturing the
   covered window, typing through accessibility, typing and clicking with events sent to TextEdit,
   and whether your pointer or the app in front changed. Close the document without saving.

   ```bash
   PYTHONPATH=brain:. .venv/bin/python -m tests.live.background_selftest --i-will-watch
   ```

   Add `--save-window-shot ~/Desktop/window.jpg` to look at the capture, and `--app NAME` to try
   another harmless app with a text field focused.
4. Start the brain. The log shows `control ON (background): ...`.

   ```bash
   scripts/jarvis-local.sh 8791 --allow-control --control-mode background
   ```

5. Keep working in another app and ask, for example, "in TextEdit, type hello world". Your pointer
   must not move, and the app in front must not change.

**Jarvis's cursor.** In every mode the brain sends a `cursor` message before and after each action:
where Jarvis acts on the screen, a short label ("click at 512, 300", never the typed text), and in
background mode the app's window. The page shows it as one line in the task panel; the desktop apps
draw a pointer there.

Rules the brain checks before every single action:

| Rule | Dry run and drive | Background |
|---|---|---|
| Stop | STOP, the stop phrase, or a stopped job: no further action. Held keys and buttons are released | The same |
| You moved the mouse | The pointer is more than 8 points from where Jarvis left it: the job ends. In a dry run Jarvis never moves the pointer, so any movement is yours | Not checked: your pointer is yours |
| Deny list | No input while a terminal, password manager, System Settings, Script Editor, Automator, Shortcuts, Activity Monitor or an editor with a built-in terminal is **in front**. `--control-allow-app BUNDLE_ID` removes one entry | The **job's app** may not be one of them, checked when it is chosen and when the job starts. No other app is ever acted on |
| The app | | It must still run as it did when the job started, and not be in front (you may be using it); an app that comes to the front during an action ends the job |
| The window | | A click goes only where the latest screenshot showed the window; if it moved, Jarvis looks again first |
| Password fields | No typing while secure keyboard entry is on | No typing unless the app's focused field can be read, belongs to the app, is a plain text field and not a password field; no key presses in a password field |
| Dangerous keys | Log out, lock, restart, shut down and force quit are refused | Also switching apps, Spotlight, quitting, hiding, minimising, full screen, screenshots, Mission Control, spaces, the menu bar and the Dock |
| Drag, right-click | Allowed | Refused |
| Limits | 50 actions, 10 minutes, at most one action every 150 ms | The same |

A dry run shows these refusals too, so you see what drive mode would have refused on the screen as
it is now.

## Voice providers

Choose the voice in Settings, or with `--backend` at start (which locks it on the screen).

| Voice provider (`--backend`) | Default model | Extra package | Credentials | Status |
|---|---|---|---|---|
| `openai` | `gpt-realtime-2.1` | in `requirements.txt` | `OPENAI_API_KEY` | Measured |
| `gemini` | `gemini-live-1` (`gemini-4-live` also works) | `pip install 'google-genai==3.9.0'` | `GEMINI_API_KEY`; or `--gemini-platform vertex` with Google application default credentials | Never run |
| `xai` | `grok-voice-3.0` | none | `XAI_API_KEY`, or your own `--xai-secret-source` function | Never run |
| `local` | `qwen3-asr-0.6b` and `qwen3-tts:Ryan` | `mlx-audio` | `OPENAI_API_KEY` for Hybrid, none for Local voice | [Measured](docs/bench-qwen-voice.md) |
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

## Run everything on this Mac

Each role can be set to **On this Mac**: a model served on this Mac by Ollama or LM Studio, through
their OpenAI-compatible endpoint. The voice can be on this Mac too (`--backend local`), and offline
mode keeps the brain from connecting anywhere else.

### What stays on this Mac

When a role is set to On this Mac, Jarvis sends that role's data only to a program on this Mac's own loopback address (127.0.0.1, ::1 or localhost). Jarvis checks the address, not the program behind it: make sure the server on that port is the one you started. Jarvis cannot see what that program does next. Ollama can send 'cloud' models to ollama.com, so Jarvis refuses every model whose name ends in :cloud or -cloud, and, before each call, every model Ollama lists as remote. Set OLLAMA_NO_CLOUD=1 to hide them. When the voice or the talk model is not on this Mac, a short summary of each job's result still goes to that company.

### Local models for zoom, jobs, apps and memory

These models cost nothing and need no key. They are slower than the cloud models, and small ones make more mistakes: control jobs with a local model are not tested, so start with Dry run. A small talk model mishears and starts jobs you did not ask for more often: keep job approval on Ask every time. Small models follow text inside files more easily; the sandbox, the folders and the Allow click still apply.

### The local voice

With local speech, your Mac transcribes your voice and synthesizes the answer. The answer comes after you stop talking, sentence by sentence, and Jarvis starts to speak while the rest is still being written; the local voice is still slower than the realtime voices. The talk model can be on this Mac or OpenAI; with OpenAI, the text of what you say, what Jarvis remembers about you and the answers of zoom and jobs go to OpenAI, and the hour cap counts it when the talk model has a price. The Apple speech helper reports itself as on-device; Jarvis cannot check that, and it runs the helper with no keys in its environment. Jarvis uses automatic turn detection when available. The fixed fallback waits 700 ms. Use `--vad-silence-ms 600` to reproduce the benchmark setting.

### Offline mode

With --offline, or the Offline box in the settings, every model must be on this Mac and the brain refuses any connection to another computer. The settings show: What leaves your Mac: nothing (offline mode: the brain refuses other connections), and the programs on this Mac that Jarvis connects to. Offline mode covers the brain only: not the programs it starts (say, the speech helper) and not the local servers, which can still connect elsewhere (Ollama downloads its own updates, for example). A cloud call that is already running when you turn offline on may still finish. The guard covers the brain's own Python network calls, not native code inside optional packages that opens its own connections. Control jobs in background or drive mode can use other apps on this Mac, and those apps can send what Jarvis types into them; the settings say so.

### Try it on your Mac

The following alternative setup uses Ollama and a whisper server. For the measured Qwen3 voice profiles, see [Hybrid voice](#hybrid-voice-is-the-default).

1. Install Ollama (https://ollama.com/download, or `brew install ollama`). Quit the Ollama app first
   (it holds port 11434 with its own settings), then in one terminal:

   ```bash
   OLLAMA_CONTEXT_LENGTH=16384 OLLAMA_NO_CLOUD=1 OLLAMA_KEEP_ALIVE=30m ollama serve
   ```

   Or keep the app: set `disable_ollama_cloud` in `~/.ollama/server.json` and restart it
   (https://docs.ollama.com/faq). Either way the Ollama log should say `Ollama cloud disabled: true`.

2. In another terminal, get the models (about 11 GB of disk in all):

   ```bash
   ollama pull qwen3:4b-instruct-2507 && ollama pull qwen3-vl:4b-instruct && ollama pull qwen3:8b
   ```

3. Speech to text, one of:
   - whisper.cpp server:

     ```bash
     git clone https://github.com/ggml-org/whisper.cpp && cd whisper.cpp
     cmake -B build && cmake --build build -j --config Release
     ./models/download-ggml-model.sh large-v3-turbo
     ./build/bin/whisper-server -m models/ggml-large-v3-turbo.bin --host 127.0.0.1 --port 8178 -l auto --inference-path /v1/audio/transcriptions
     ```

   - or MLX in Jarvis's Python: `.venv/bin/pip install mlx-whisper==0.4.3`, then download the model
     once: `.venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('mlx-community/whisper-turbo')"`,
     and start Jarvis with `--model mlx-whisper`.
   - or the Mac app, which brings Apple's speech (`apple-speech`). The app must not sit in a folder
     Jarvis may write.
4. Start Jarvis:

   ```bash
   PYTHONPATH=brain .venv/bin/python -m jarvis serve --backend local --model whisper-server --voice default \
     --talk-provider local --talk-model qwen3:4b-instruct-2507 \
     --look-provider local --look-model qwen3-vl:4b-instruct \
     --worker-provider local --worker-model qwen3:8b \
     --control-provider local --control-model qwen3-vl:4b-instruct \
     --summary-provider local --summary-model qwen3:4b-instruct-2507 --offline
   ```

5. Open the printed address, click **Start**, say "what time is it". Read the `local voice turn` line
   in the terminal. Check `ollama ps`: the CONTEXT column should say 16384.
6. If you use control jobs: check that Jarvis refuses to use the Ollama and LM Studio apps
   (`osascript -e 'id of app "Ollama"'` and `osascript -e 'id of app "LM Studio"'` print the ids
   Jarvis must refuse; please report them if they differ from the deny list).

LM Studio instead of Ollama: load the models in LM Studio with a context length of 16384, run
`lms server start` (https://lmstudio.ai/docs/developer/rest/endpoints), and add
`--local-url http://127.0.0.1:1234/v1` with LM Studio's model ids. Use instruct models: LM Studio
cannot turn a thinking model's thinking off from Jarvis.

### Limits

The [M5 Pro replay](docs/bench-qwen-voice.md) used Qwen3 speech and measured the delay until the first reply audio. An OpenAI talk call that you interrupt before it answers is not counted by the cost meter. When the fallback detector uses loudness, a loud short sound, such as a door, can start a turn and stop an answer that is playing. Its text is dropped when it is one of the phrases speech-to-text writes for noise ("you", "thank you"), so it is not answered.

## Memory, cost caps, standby

**Memory.** Say "remember that I prefer metric units". The fact is stored on your Mac and given to
the model at the start of later sessions, marked as notes and never as instructions. The **Memory**
panel lists the facts and deletes them; no model can delete one. At the end of a session a short
summary (at most five lines) is written by the Memory model (Claude Haiku 5.5 by default). Memory can
be turned off in Settings or with `--no-memory`.

**Cost.** The page shows dollars for this session, the last hour and today. The meter's tooltip
splits today by the role that spent it (voice, talk, vision, worker, control, summary); a day counted
before the split was kept shows its earlier dollars as "unknown". Two caps stop spending:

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
| On-demand look at the front app | The live voice provider | Temporary files only on fallback |
| Images attached to a message | The live voice provider when you send | A preview in chat history except in temporary chats |
| Saved chats | Recent text when you continue a conversation | Messages and previews in `~/.jarvis/chats/history.sqlite3` |
| Screenshots you ask Jarvis to take | A smaller copy goes to the chat and the live voice provider when supported | The original PNG in `~/Pictures/Jarvis` and a preview in saved chats |
| Zoom snapshot | The Zoom provider (one call) | No |
| File content read by a job | The Jobs provider | No |
| Screenshots of a control job (dry run and drive) | Control provider for full jobs. Live voice, decision and vision providers as needed for live actions | Temporary files only on fallback |
| Screenshots of the one app's window in a background control job | Same providers as above | Temporary files only on fallback |
| The conversation, for its summary | The Memory provider | The summary, in `~/.jarvis/memory/` |
| The job's result | Only a short summary goes to the voice provider | No |
| Settings | Nowhere | `~/.jarvis/settings.json`: providers, model ids, voice, folders, limits. Never a key |
| Audit log of jobs and of each Apply | Nowhere | `~/.jarvis/audit/`: paths, commands, exit codes, the names of changed settings. Never file content, command output, typed text or images |
| Undo snapshots | Nowhere | `~/.jarvis/undo/` (the 10 newest) |
| Memory facts and summaries | Given to the voice provider at the start of a session unless you use **New chat** | `~/.jarvis/memory/` |
| Spending totals | Nowhere | `~/.jarvis/usage/` |
| Spoken answers (local voice) | Nowhere | No (a temporary text and audio file exists for a moment and is removed) |

With a role On this Mac, that role's data goes only to a program on this Mac; when the voice or talk model is not on this Mac, a short summary of each job's result still goes to its company.

By default, OpenAI handles talk and decisions. Anthropic handles zoom, jobs, control and summaries. With OpenRouter, the data goes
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
| Basics | `--backend` | Settings, else `local` | Voice provider: `openai`, `gemini`, `xai`, `local` (the voice on this Mac), or `fake` (no provider) |
| | `--port` | 8791 | Port on 127.0.0.1 |
| | `--model`, `--voice` | Settings, else per provider | Voice model and voice. Hybrid uses `qwen3-asr-0.6b` and `qwen3-tts:Ryan`. Use `--voice default` for macOS speech. |
| | `--language` | Settings, else `en-US` | Language tag |
| Automation | `--allow-browser` | Off | Enable a separate Chromium window when online |
| | `--assistant` | Off | Enable [personal assistance](docs/personal-assistant.md) with available tools and permissions |
| | `--proactive` | Off | Enable reminders, project watches, scheduled read jobs and, with browser access, public page watches |
| Turn taking | `--turn-detection` | `semantic_vad` | OpenAI waits for a complete thought. The [faster command settings](#faster-spoken-commands) use `server_vad` by default. Setting a silence duration or threshold also selects `server_vad`. |
| | `--vad-silence-ms` | provider's; 700 for `local` | Silence that ends your turn (OpenAI, Gemini, `local`: 200 to 3000) |
| | `--vad-eagerness` | provider's | OpenAI with `semantic_vad` |
| | `--transcription-model` | per provider | Model that writes down what you say |
| | `--echo-guard` | `auto` | Keeps Jarvis's own voice out of the mic while it speaks, for every provider: `auto` (loudspeakers), `half-duplex` (Jarvis does not listen while it talks) or `off` (headset). See [Loudspeakers](#loudspeakers-jarvis-hearing-itself) |
| Gemini | `--gemini-platform` | `developer` | `developer` or `vertex` |
| | `--gemini-start-sensitivity`, `--gemini-end-sensitivity`, `--gemini-media-resolution` | provider's | Fine tuning |
| xAI | `--xai-secret-source` | none: the brain uses `XAI_API_KEY` | `module:function` that returns a client secret |
| | `--xai-reasoning-effort` | `high` | `high` or `none` |
| On this Mac | `--talk-provider`, `--talk-model` | Settings, else `openai`, `gpt-6-luna` | Provider (`local` or `openai`) and model that answer when the voice is `local` |
| | `--local-url` | Settings, else `http://127.0.0.1:11434/v1` (Ollama) | Loopback address of the model server on this Mac, ending in `/v1`; LM Studio is `http://127.0.0.1:1234/v1` |
| | `--stt-url` | Settings, else `http://127.0.0.1:8178/v1/audio/transcriptions` | Loopback address of the speech-to-text server (`whisper-server`) |
| | `--stt-model` | Settings, else the engine's default | Hugging Face id already downloaded, or a folder, for `mlx-whisper` and `parakeet-mlx` |
| | `--speech-helper` | Settings, else none | Full path of the Apple speech helper (`apple-speech`). Jarvis refuses a helper that another user could change, or swap through a folder on its path |
| | `--speech-rate` | Settings, else 0 | Words per minute for `say`: 0 (the system's rate) or 90 to 360 |
| | `--offline`, `--no-offline` | Settings, else off | Offline mode: every role on this Mac, and the brain refuses other connections |
| | `--voice-from-app` | off | `--backend`, `--model`, `--speech-helper` and `--offline` only say how to start; Settings may change them while Jarvis runs. The Mac app passes it |
| Zoom | `--look-provider`, `--look-model` | Settings, else `anthropic`, `claude-haiku-5-5` | Provider and model that read snapshots |
| Jobs | `--worker-provider`, `--worker-model` | Settings, else `anthropic`, `claude-sonnet-5-5` | Provider and model of read and write jobs |
| | `--read-root` | Settings, else your home folder | Folder jobs may read (repeatable) |
| | `--write-root` | Settings, else none | Folder write jobs may change (repeatable) |
| | `--tool-path` | none | Extra folder of programs for sandboxed commands |
| | `--worker-network` | Settings, else off | Network for sandboxed commands |
| Control | `--allow-control` | Settings, else off | Offer control jobs (a dry run unless `--control-mode drive` or `background`) |
| | `--control-mode` | `dry-run` | `dry-run` shows what Jarvis would do; `background` works in one app with its own cursor; `drive` uses the mouse and keyboard |
| | `--no-control` | Settings, else off | No control jobs, whatever the settings say; not with `--allow-control` or `--control-mode`. The folders still come from the settings |
| | `--control-provider`, `--control-model` | Settings, else `anthropic`, `claude-sonnet-5-5` | Provider and model of control jobs |
| Approvals | `--permission-mode` | `auto` | `auto` skips task and action approval for enabled access, including sending and deleting |
| | `--write-approval` | `each` | `each`, `session` or `never`: when write jobs ask for Allow. A start option only, not a setting |
| | `--control-approval` | `each` | `each`, `session` or `never` (dry run only): when control jobs ask. A start option only, not a setting |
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
node --test web/tests/*.test.mjs
```

`make test` runs both. Some tests depend on optional packages or filesystem support.
The real macOS sandbox checks take about a minute. On a Mac, also run the native suite with
`swift test --package-path app`. For visual checks, set `JARVIS_SNAPSHOT_DIR` to an output directory.
The browser's `web/orb.png` uses the `orb-live-standby.png` snapshot from the native shader.

Scripts under `tests/live/` talk to real services or to your real machine:

| Script | What it checks | Cost |
|---|---|---|
| `sandbox_selftest` | The sandbox on this machine | Free |
| `control_selftest` | Permissions and tools for control jobs | Free |
| `background_selftest` | What background mode can do in one harmless app on this Mac | Free |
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
  providers/                 chat models of the other roles: the catalogue, OpenAI, xAI, OpenRouter, Gemini, models on this Mac
  live/                      voice providers: openai, gemini, xai, fake, and the voice on this Mac (local_voice/)
  tools/                     tools the voice model may call
  worker/                    jobs: file tools, sandbox, undo, audit, secret masking
  control/                   control jobs: screen, mouse, keyboard, guards, the dry-run driver
  lifecycle/                 image pacing, cost meter, voice wake
  memory.py                  facts and session summaries
protocol/jarvis.v1.json      every message between page and brain
web/                         the Chrome page (plain JavaScript)
app/                         the native Mac app (Swift package; app/scripts/build-app.sh)
desktop/                     the desktop app: Rust core (Tauri) and its window
scripts/jarvis-local.sh      start script
tests/                       unit, integration and live scripts
```

## Known limits

- A dry run plans from one view of the screen; it cannot see what an action would change.
- Control jobs in drive mode check only the app in front. A click on a visible window of another app,
  the Dock and the menu bar are not checked. Only mouse movement takes over, not a key press.
- Background mode acts in one app, but what that app does is up to it: Finder can open a script, a
  browser can open a download or a link that starts another app. The deny list covers the apps a job
  works in, not what they start; the job stops when an app comes to the front, not before. Prefer
  harmless apps, and keep Finder and browsers for jobs you watch.
- A pop-up button pressed through accessibility can open a menu that the window capture does not
  show.
- Sound from another app (a video) can be heard as your voice. With a permission for this session
  nothing else stands between such a sentence and a job in that app; STOP ends the permission.
  Many apps may ignore input while they are not in front; the self-test tells you for one app.
- Background mode does not give the model a list of the app's elements yet: it acts on what it sees
  in the window, and the accessibility layer only helps where it clicks.
- While a control job runs, typing to Jarvis in its page is refused (the job could type there);
  talk instead.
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
