# Jarvis workflows

Start a regular chat with `--assistant`. File agents need a configured file worker and read roots. Projects and saved demonstrations need memory. Demonstrations also require `--allow-browser`, the browser extra and Chromium. [Setup and workspace connections](personal-assistant.md).

```sh
scripts/jarvis-local.sh --assistant --allow-browser --proactive
```

The assistant flag grants no additional folder access or account permissions. The five tools are hidden in fresh and temporary chats.

## Undo

“List my reversible changes.” Then say “Undo the last reversible change” or specify its ID. Review the exact operation on the approval card. The list contains up to 24 supported changes in the current chat. If another action happened more recently, confirm you want the listed one.

| Change | What can be restored |
| --- | --- |
| Worker write job | The last eligible job’s snapshot of its write folders. This can replace later edits. The existing worker keeps displaced content according to its restore policy. |
| Mac audio | The previous volume and mute state, only while they still match Jarvis’s change. |
| Browser | Restore a checkbox or clear a previously empty plain text field on the same page, provided the original control and value still match. |
| Schedule | Cancel future runs of a newly created, unchanged schedule. |
| Saved fact | Remove the exact fact added in this session. |

Browser undo only changes the control. It cannot recall a submission or reverse a remote update. Clipboard changes, external sends, arbitrary shortcuts, credentials and overwritten text are excluded. An assistant refusal or an unverified result means you should check the resource.

## Notifications

“Batch routine notifications for 30 minutes.” “Read my deferred notifications.” “Resume notifications.”

Chat messages remain visible. Speech waits while you are talking, receiving an answer, reviewing a confirmation, in a meeting or translating. Focus mode defers routine speech. Timed reminders can break through focus once the voice is free. Identical announcements within a minute are suppressed. A digest covers up to five of the latest 20 queued items. STOP clears the queue. Safety and spending warnings use their existing delivery paths.

## Parallel read agents

“Start three parallel agents to review my checkout project and its tests.”

One approval starts separate research, review and test-coverage workers. A two-agent run uses review and tests. Each agent uses the same configured read boundaries and its own model conversation, with a three-minute limit. Each can incur provider costs. The team cannot write files or run test commands. Successful reports survive another agent’s failure. Ask for agent team status or say “Cancel the agent team.” STOP, hitting a spending cap or ending the session also cancels the team.

## Project context

1. “Open a project called Atlas.” Review approval for local checkpoints and sharing its recap.
2. “Save an Atlas checkpoint. We chose SQLite. Next, test migration rollback.”
3. “Where did we leave off on Atlas?”
4. “Close the project.” This ends automatic tracking. Reopen it in a later chat.

Checkpoints hold decisions, files, blockers, next steps and short summaries of file jobs and agent teams. The recap uses the latest values and six recent entries. These are saved observations and can go stale. There is no continuous screen recording or repository indexing. Ask to delete a project to remove its checkpoints. Up to 40 projects with 50 entries each and 30 learned workflows share a private local `projects.json` in the memory folder.

## Teach by demonstration

1. Open a page in Jarvis’s Chromium window. Use an HTTP or HTTPS page without URL parameters or fragments.
2. “Start teaching a workflow called Travel in browser tab one.” Approve the five-minute recording window.
3. Fill a labelled text field such as City and change a checkbox. Stay on that page.
4. “Finish the demonstration.” Check the recorded labels and checkbox states before saving.
5. “Replay Travel in tab one with City set to Paris.” Review the plan and approve each change. Missing values prompt clarification.

Recording captures up to eight labelled text and checkbox operations. It saves field names and checkbox states, never typed text or keystrokes. Do not demonstrate sensitive forms. Replay values supplied by voice follow normal chat privacy settings. Buttons, submissions, passwords, native clicks, cross-frame interactions and page navigation are excluded. Replay stops at a refusal, changed page or failed verification. Completed steps remain applied. Say “Discard the demonstration” to stop without saving.

## Verification

```sh
PYTHONPATH=brain:. .venv/bin/python -m pytest -q tests/unit/test_assistant_workflows.py
PYTHONPATH=brain:. .venv/bin/python -m tests.live.workflows_voice mytrial
```

The second command uses paid OpenAI Realtime inference and synthetic macOS speech. Use a fresh tag. The five voice trials checked actual state changes for schedule undo, timed focus, three simulated file workers, project recall and starting a demonstration in an isolated Chromium tab. All five passed. The initial team request required two proposals. A retest with the simpler count parameter started all three workers in one call.

Separate checks exercised save, reload, replay, checkbox undo and rejection of a later manual field edit in Chromium. In an isolated test with three real configured OpenAI file workers, the team identified a subtotal bug and a missing test case. These small samples do not establish general accuracy.
