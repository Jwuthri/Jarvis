# Freefall: setup and app, for reference

Freefall is another Mac assistant. It sees your screen, hears your voice and acts in your apps. We keep these screenshots because its first-run setup and menu bar app are a good model for how Jarvis could feel. Everything below comes from these screenshots only. We have not read its code.

## The flow at a glance

```
First run (one window, 3 steps + a practice step)
  1 Agent ──► "What is sent, and to whom" ──► 2 Permissions ──► 3 Voice ──► Try it safely ──► Done
                                                                                              │
Every day                                                                                     ▼
  Menu bar icon ──► popover: ask box, mode (Dry-run / Background / Drive / Guide), Live, Recent
  ^Space from any app ──► talk  ·  Esc Esc ──► stop everything
```

A progress pill at the top right (`1 Agent · 2 Permissions · 3 Voice`) shows where you are. A finished step gets a check mark. Each step has Back, and most have Skip, so setup never traps you.

## 1. Pick your agent

![Pick your agent](1-agent.png)

- The agent is the model that "plans every step".
- Freefall looks for accounts **already signed in on this Mac**. ChatGPT is found through the Codex CLI and uses your ChatGPT plan, with no API key. Claude shows as signed in, but Freefall offers "Add Anthropic key", because only Anthropic's own apps can use a Claude plan.
- Each choice says plainly where data goes: "Data goes to OpenAI".
- "Freefall only asks each tool whether it is signed in. It never opens their sign-in files."
- There are other ways in: **Configure manually**, a **Demo model** ("Just looking?"), and "See it work first: try *scroll down*".

## 1b. What is sent, and to whom

![What is sent, and to whom](2-what-is-sent.png)

- A drawing shows "Your screen" with an arrow to "OpenAI": the data path as a picture.
- One plain paragraph: Freefall sends your screen, your voice and the text of the app you are using to OpenAI, while it is running. With memory on, requests also carry a short list of recent tasks and stated preferences, kept on the Mac in `~/.freefall`.
- "Nothing leaves your Mac until you agree." The button is **I understand**, not "Next".
- A **Share** choice here: *Whole screen* or *Private mode: one app* (only the windows of one app you pick). It can be changed later in Settings > Privacy.

## 2. Permissions

![Permissions](3-permissions.png)

- Three tiles with verbs, not macOS names: **Act** (Accessibility), **See** (Screen Recording), **Hear** (Microphone). Each tile shows its state.
- One row per permission, with a one-line reason ("See your screen, so it knows where to click"). The next one to grant is highlighted, with an **Open Settings** button that opens the right System Settings page.
- Granted rows fold away with a green "Allowed". A counter shows "1 of 3 allowed".
- "Not now? Continue, and turn them on later." If macOS makes you quit and reopen the app, setup resumes at this step.

## 3. Voice

![Voice](4-voice.png)

- "Hold ^control + space to talk, in any app." The shortcut is drawn as keycaps.
- **Speech to text** offers local models with size and trade-offs: Parakeet v3 (recommended), Canary 180M Flash, Whisper Small, Whisper Turbo. **Cloud** needs no download, and the screen says your voice then goes to the companies you agreed to.
- "Nothing downloads until you pick a model."
- Answers are **written on screen**. Speaking them out loud is an option, off by default.

## 4. Try it safely

![Try it safely](5-try-it-safely.png)

- A **practice app** inside the setup window (a fake "Directory" with a search box). **Show me** runs a demo on it, so nothing on your Mac is touched. There is also "a dry run on your own screen".
- **Mode:** *Background: acts for you* or *Guide: points, you click*.
- Safety, stated once and simply: **Esc Esc** stops everything at any time. It asks first before sends, deletes, purchases, payments and passwords.
- Two switches: *Open Freefall at login* (off) and *Remember my recent tasks* (on, kept on the Mac, a short summary goes with each request).

## 5. The app: menu bar popover

![Menu bar](6-menu-bar.png)

- The menu bar always shows **"Shared with OpenAI when you ask"**, so what is shared is never hidden.
- The popover has:
  - a status dot ("Ready") and a gear;
  - an **ask box** with a mic button. "Hold ^Space to talk from any app" and a hint, "Instant: scroll down";
  - **Live**: "Talk while it watches and acts", off by default;
  - the **mode** as a segmented control: *Dry-run · Background · Drive · Guide*. The current one is explained in a line ("Acts in your apps while you keep working. Your pointer stays put.");
  - **Recent** tasks with "See all", and History, Settings and Quit at the bottom.

## What we want to take from it

- **Consent as a screen.** One plain paragraph on what goes where, a picture of the data path, and an "I understand" button. The same line stays visible in the menu bar afterwards.
- **Reuse what is on the Mac.** Detect signed-in CLIs and accounts before asking for an API key. Never read their credentials.
- **Permissions as verbs** (Act, See, Hear), one at a time, each with a button to the right settings page, and setup that resumes after a relaunch.
- **A safe first run.** A practice app and a dry run before the agent touches anything real.
- **Modes that say who drives:** dry-run, background (your pointer stays put), drive, guide (it points, you click).
- **One stop gesture everywhere** (Esc Esc), plus "asks first before sends, deletes, purchases, payments and passwords".
- **Local speech-to-text as a choice,** with honest sizes and speeds, and cloud as the no-download default.
- **Push-to-talk from any app** (^Space), with live, always-listening conversation as an opt-in.

## Where Jarvis stands today

| | Freefall | Jarvis |
|---|---|---|
| Main surface | Menu bar popover | A window (Tauri, Swift or a Chrome page) |
| Talking | Hold ^Space; Live is opt-in | Always-on realtime voice conversation |
| Speech to text | Local models or cloud | The OpenAI Realtime voice model |
| Agent account | Reuses a signed-in ChatGPT (Codex CLI) or an API key | API keys from the Keychain or environment |
| Consent screen | Yes, before anything is sent | No dedicated screen |
| Permissions | Guided step, one at a time | Text in Settings and logs |
| Practice / dry run | Practice app and dry run in setup | `--control-mode dry-run` flag only |
| Stop | Esc Esc, everywhere | STOP button, spoken stop phrase, moving the mouse |
