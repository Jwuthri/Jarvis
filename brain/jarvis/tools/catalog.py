"""``voice_tools``: the registry of every tool the voice model is offered."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from jarvis.control.live import LiveControl
from jarvis.memory import MemoryStore
from jarvis.tools.act import act_tools
from jarvis.tools.look import JobViews, VisionClient, look_closely_tool
from jarvis.tools.memory import OnAdded, remember_tool
from jarvis.tools.registry import Tool, ToolRegistry
from jarvis.tools.snapshot import SnapshotBroker
from jarvis.tools.tasks import task_tools
from jarvis.worker.jobs import JobManager


def voice_tools(
    snapshots: SnapshotBroker,
    vision: VisionClient | None,
    jobs: JobManager | None,
    user_inputs: Callable[[], int],
    *,
    capped: Callable[[], bool],
    memory: MemoryStore | None = None,
    on_remembered: OnAdded | None = None,
    workspace_request: Callable[[], Awaitable[str]] | None = None,
    job_views: JobViews = lambda: None,
    screenshot: Tool | None = None,
    inspect_screen: Tool | None = None,
    act: LiveControl | None = None,
    automation: tuple[Tool, ...] = (),
    assistant: bool = False,
    assistant_request: Callable[[], Awaitable[str]] | None = None,
) -> ToolRegistry:
    """The registry of every tool the voice model may call.

    A tool that cannot work is not offered at all: measured with look_closely missing, the model
    promised to zoom in without having a tool. So look_closely needs a vision client, the
    task tools need a job manager, which exists only when the worker is installed, and remember needs
    the memory store, which exists unless the brain was started with --no-memory. ``capped`` tells
    whether a spending cap holds (run_task is refused then); ``on_remembered`` runs after a fact is stored;
    ``job_views`` gives look_closely the last control job's screenshot while no window is shared;
    ``screenshot`` is take_screenshot, built by the session only where it may be offered. ``act`` is live
    control: the voice model gets the action tools and acts in apps itself; run_task offers control access only
    when a full control job can run (the escalation path).
    """
    tools: list[Tool] = []
    if vision is not None:
        tools.append(look_closely_tool(snapshots, vision, job_views, on_demand=inspect_screen is not None))
    if jobs is not None:
        tools.extend(task_tools(
            jobs, user_inputs, capped, control=act is None or act.can_escalate,
            before_control=None if act is None else act.yield_to_task,
        ))
    if act is not None:
        tools.extend(act_tools(act))
    if memory is not None:
        if on_remembered is None:
            raise ValueError("the remember tool needs on_remembered")
        tools.append(remember_tool(memory, on_remembered, transcript=workspace_request))
    if inspect_screen is not None:
        tools.append(inspect_screen)
    if screenshot is not None:
        tools.append(screenshot)
    if assistant:
        from jarvis.tools.assistant import specialize
        tools.extend(specialize(tools, assistant_request))
    return ToolRegistry([*tools, *automation])
