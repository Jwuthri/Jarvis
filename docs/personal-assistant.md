# Personal assistance

Start a regular chat using the workspace launcher. Enable the tools explicitly with `--assistant`. For timed briefings include `--proactive`.

```sh
.venv/bin/python scripts/jarvis-workspace.py --assistant --proactive
```

The launcher needs the [workspace MCP dependencies](../README.md#native-mac-tools-mcp-and-verification). The standalone brain also accepts `--assistant` without workspace accounts. Jarvis offers tools according to enabled providers, folders and permissions. To enable a project's file and coding tools, configure the worker and grant read and write access to that project only. The flag itself grants no access.

See [Jarvis workflows](assistant-workflows.md) for undo, intelligent notifications, parallel agents, project context and browser demonstrations.

## Try these commands

| Say | What happens |
| --- | --- |
| “Learn a correction. When you hear Ellio, I mean Elio.” | Review the spelling on the approval card. Future regular conversations use the memory. OpenAI receives the latest 16 preferred terms as transcription hints on connection. Delete the corresponding fact in Memory to remove the hint on the next connection. |
| “Give me my daily briefing every morning at eight.” | Review the enabled sources and local time. Use “List scheduled tasks” and “Cancel scheduled task” to manage it. Omit the time for an immediate briefing. |
| “Search everywhere for Atlas, including my files and memories.” | Review the queries. Jarvis searches permitted filenames, memory, and enabled Gmail, Calendar, Drive and Notion connections. Gmail can use a separate query such as `from:Julien filename:pdf newer_than:7d`. |
| “Start a persistent research mission called Travel. Read my city note and then my budget note.” | Review the read plan, approve it and continue talking. Jarvis posts the result in chat. |
| “Fix the failing tests in my project and show me the diff.” | The existing write worker receives a request to reproduce, edit, rerun tests and report a patch excerpt. Its folder restrictions, network settings, approval policy and undo capabilities apply. |
| “Why am I getting this error on screen?” | Jarvis uses the guarded foreground window inspection or a shared view to explain the visible evidence and suggest a check. The diagnosis tool takes no corrective action. |
| “Start meeting transcription.” | Confirm consent. Jarvis listens quietly. Say or type “Jarvis end meeting” for a spoken summary with decisions, questions and assigned tasks. |
| “Start live translation into English.” | Confirm consent. Jarvis translates incoming microphone utterances aloud. Say or type “Jarvis end translation” to exit. |

## Scope and privacy

**Microphone modes** use OpenAI Realtime with the currently selected input. They do not capture system output directly. Get consent from everyone before starting. Speech goes to the provider. Normal transcript and history settings apply. Tools are blocked while listening. STOP abandons the mode without requesting a summary. The separate meeting buffer keeps up to the latest 500 utterances or 24,000 characters in memory. A summary can miss details or assign the wrong owner. Review it before acting. No tasks are created automatically.

**Daily briefings** sample up to six upcoming Google Calendar events, detect overlapping timed events today, and include up to three important unread Gmail messages from the last day and five pending local reminders. Calendar and Gmail require connected accounts. Scheduled runs use the sources named at approval, while connected in a regular live or standby chat. New sources require a new schedule. Standby delivers text without speech. Search is bounded and does not index file contents.

**Mission control** uses memory storage and an enabled workspace. Ask “List my research missions” for IDs, progress and attempt budgets. Ask to show, pause, resume, cancel or delete a mission by ID. Three missions can run concurrently. Each executes up to eight ordered read steps. A failure pauses subsequent reads. A connection failure can retry once within a step. The attempt budget limits steps, including resumed attempts. Provider spending caps remain separate. A resume requires fresh approval and skips completed steps. STOP, ending a session or a restart leaves unfinished missions paused. Mission titles, queries and short results remain in `workspace-missions.json` inside the local memory folder until deleted. The board retains up to 30 missions. Autonomous writes and arbitrary shell commands are outside its scope.

## Verify

```sh
PYTHONPATH=brain:. .venv/bin/python -m pytest -q tests/unit/test_personal_assistant.py
PYTHONPATH=brain:. .venv/bin/python -m tests.live.assistant_voice mytrial
PYTHONPATH=brain:. .venv/bin/python -m scripts.report_assistant_voice mytrial
```

The second command uses paid live inference, macOS synthetic speech, isolated files and notes, a staged error image and a simulated coding worker. Use a fresh tag. Inspect replies and tool logs in `tests/live/results/integrations`. Meeting and translation tests feed additional speech, so their answer timings include the extra utterances.

## Voice replay

The first scored combined replay (`personal4`) passed 5/8. The worker and foreground inspection were reached through general tools and translation repeated the opening command. After routing those requests through the same guidance, waiting for worker completion and excluding the activating speech item, a fresh combined replay (`personal8`) passed 8/8. The last replay ran up to three isolated sessions concurrently. Each case used a single top-level call.

| Scenario | First replay | Final replay | Final first call (ms) | Final answer (ms) |
| --- | --- | --- | ---: | ---: |
| correct_vocabulary | Pass | Pass | 902 | 1470 |
| daily_briefing | Pass | Pass | 918 | 1434 |
| universal_search | Pass | Pass | 818 | 1323 |
| mission_board | Pass | Pass | 933 | 1628 |
| coding_task | Fail | Pass | 1016 | 1432 |
| diagnose_screen | Fail | Pass | 800 | 1344 |
| meeting | Pass | Pass | 768 | Multi-turn |
| translate | Fail | Pass | 812 | Multi-turn |

Median time from speech end to first answer audio was 1.43 seconds for the six single-command cases. For jobs this can be an acknowledgement or approval prompt. These measurements cover one script per feature, with simulated clicks. The briefing trial had only reminders enabled and the search trial covered local filenames and memory. They do not establish accuracy across accents, real meetings, production accounts or real code repairs.
