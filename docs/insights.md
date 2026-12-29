# Voice follow-ups and visual results

Run a regular chat with assistant tools enabled. This example enables the workspace servers, reminders and native Mac tools. Omit permissions you don't need.

```sh
.venv/bin/python scripts/jarvis-workspace.py --assistant --proactive --allow-macos
```

| Try saying | What happens |
| --- | --- |
| “Watch the Notes window titled Atlas for five minutes.” Then “What changed on screen?” | After approval, Jarvis samples visible text in that window every three seconds and reports new additions and removals on request. |
| “In my knowledge graph, link Alice to Atlas as manager.” Then “How is Alice connected to Atlas in my knowledge graph?” | Jarvis asks before saving the link. It can follow up to six links in either direction and shows each relationship in its original direction. Ask it to unlink the same relationship to remove it. |
| “Hold on.” Then “Repeat that.” | English hybrid and local voice can pause and repeat a previous spoken answer without rerunning its tools. |
| “Remind me in ten minutes to call Tom.” Then “Actually, make that tomorrow.” | With `--proactive`, review the before and after times. Approval moves the most recent one-time reminder from this chat to the same local clock time tomorrow. You can also change the message. |
| “Research and compare venue and budget using only my local notes. Show the sources.” | Review the topics and sources before Jarvis searches them in parallel. Each result has a source label. Unavailable sources are flagged. |
| “Show a bar chart of apples five, pears eight, and oranges three.” Then “Read the second row.” | Filter or sort the chart in the Mac or web client. The original row numbers stay fixed. “Show that again” restores the latest panel. |

## Scope and privacy

- Screen watching requires macOS Accessibility and Screen Recording access plus `--allow-macos`. Check the exact app and title on the approval card. All visible text in that window may be read. OCR runs locally. Sampling ends on a window mismatch, loss of access or timeout (10 minutes by default, 30 maximum). The last 20 text changes stay in session memory. “Stop watching my screen” clears the watch buffer. Reports already shared in chat can remain visible.
- Relationships are explicit, stored locally in `projects.json` and unavailable with `--no-memory`. Graph queries and requested screen reports can send results to the configured voice model.
- Research uses enabled read-only workspace sources. Adding `--allow-browser` also enables English Wikipedia and makes it the default when sources are omitted. Check the plan before approving any external query. Each run covers up to four topics and twelve topic/source pairs. It doesn't crawl arbitrary sites.
- Panels show at most 20 rows. The latest panel is the target for spoken row references.

## Voice checks

The [300-scenario report](bench-insight-voice.md) includes 20 cases per feature. The five checks below use longer conversations for a quick manual review.

With the hybrid models installed and an OpenAI key, run the following with a unique tag. This uses metered inference and temporary data.

```sh
PYTHONPATH=brain:. .venv/bin/python -m tests.live.insights_voice insights-demo
```

The five checks replay synthetic speech through Jarvis. Approvals are scripted and the window source supplies controlled text. These checks don't exercise the physical microphone, macOS capture permissions or optical recognition.
