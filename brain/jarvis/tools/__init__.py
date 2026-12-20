"""Voice tools (design section 6).

- ``registry``: the registry, the policy every call passes, and the runner that executes calls.
- ``catalog``: ``voice_tools``, the registry of every tool the voice model is offered.
- ``look`` and ``snapshot``: look_closely and the snapshots it reads.
- ``tasks``: run_task, task_status and stop_task, which drive the worker's jobs.

This file imports nothing: the worker package imports helpers from ``look`` and ``registry``, and the
task tools import the worker, so an import here would close a cycle.
"""
