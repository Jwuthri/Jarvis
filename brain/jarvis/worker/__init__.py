"""The worker (milestones M3a and M3b): a Claude agent that reads files on this machine through four
pure-Python tools the brain runs itself and, in a write job, changes files and runs commands inside an
operating-system sandbox.

- ``policy``: ReadPolicy, the one place that decides whether a path may be read or listed.
- ``fs_tools``: list_dir, read_file, find_files and search_text, their declarations for the model,
  and ``execute``, which runs one call through the policy and the redactor.
- ``redact``: removes credentials from every tool result and every audit string.
- ``audit``: the append-only JSONL audit log of job starts, job ends and tool calls.
- ``agent``: the WorkerModel seam, ClaudeWorkerModel and AgentWorker, the tool loop of read and write jobs.
- ``jobs``: JobManager, one job at a time, with its notes, client messages, the wait for a write job's
  consent, and its undo.
- ``sandbox``, ``sandbox_launch``: the OS sandbox for a write job's commands (macOS sandbox-exec, Linux
  Landlock and seccomp), its runner and the self-test that decides whether write access is on.
- ``write_tools``: write_file, edit_file and run_command for write jobs; ``policy.WritePolicy`` decides
  which paths they may change.
- ``undo``: the snapshot of the write roots taken before a write job, and its restore.

Nothing here imports ``anthropic`` at import time.
"""
