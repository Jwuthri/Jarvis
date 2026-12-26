"""How write and control jobs are approved: one setting per access level, and the permissions the user
gave for this session.

The click on Allow is the one step of a write or control job that no model can take. The voice model
also hears misheard sentences and sees text on a shared window, so the click is what stops a job that
the user never asked for. Each setting trades some of that protection for fewer clicks:

- "each" (the default): every job asks.
- "session": the first job of a scope asks, with "Allow once" and "Allow for this session". The second
  answer allows later jobs of the same scope without a card until the session ends (a new session is
  built when the brain starts and at each Apply of the settings screen), the user takes the permission
  back (``revoke``) or presses STOP (``end_session_grants``).
- "never": no job of this access level asks.

The legacy "never" flag for control covers dry runs only. Auto mode covers all enabled
access levels, including live actions and control jobs. It grants no new access. Revoking an access
level takes it out of Auto as well, including for the next action in a running job.

A revoke holds until the brain stops: the policy of a later session of the same brain run is built
with the access levels taken back (``revoked``), so an Apply never turns "session" or "never" on again.

A permission covers one scope (``Scope``): for write jobs the write folders and the network setting;
for control jobs the control mode and, in background mode, the one target app. A job of another scope
asks again. The goal is not part of the scope: it is written by the voice model, so a permission tied to
it would protect nothing.

``ApprovalPolicy.decide`` is the one place that says whether a job may start without a click. Whatever
the setting, the app deny list, the sandbox and undo of write jobs, the limits, the stop phrase and STOP
stay as they are.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from jarvis.control.dry_run import DEFAULT_CONTROL_MODE, MODE_NAMES, ControlMode
from jarvis.control.target import ControlTarget
from jarvis.worker.agent import WriteScope

log = logging.getLogger(__name__)

Approval = Literal["each", "session", "never"]
APPROVALS: tuple[Approval, ...] = ("each", "session", "never")
DEFAULT_APPROVAL: Approval = "each"  # frequency in Safe mode
DEFAULT_PERMISSION_MODE = "auto"
# How a job was allowed: by a click on its card, by a permission for this session, or by the setting "never".
Approved = Literal["click", "session", "setting"]
APPROVED: tuple[Approved, ...] = ("click", "session", "setting")
ConsentAccess = Literal["write", "control"]
DRIVE_ALWAYS_ASKS = "use --permission-mode auto to run drive jobs without approval instead of --control-approval never"
NEVER_ONLY_DRY_RUN = "use --permission-mode auto to run background jobs without approval instead of --control-approval never"


def control_refusal(approval: Approval, mode: ControlMode) -> str | None:
    """Why ``approval`` is refused for control jobs in ``mode``, or None."""
    if mode == "drive" and approval == "never":
        return DRIVE_ALWAYS_ASKS
    if approval == "never" and mode != "dry-run":
        return NEVER_ONLY_DRY_RUN
    return None


@dataclass(frozen=True, slots=True)
class Scope:
    """What a permission covers: an access level and the brain-written ``key`` that must match.
    ``text`` says it in a few words for the client."""

    access: ConsentAccess
    key: tuple[str, ...]
    text: str
    app: str | None = None  # the target app's name, for a control job in background mode


def write_scope(scope: WriteScope) -> Scope:
    network = "with network" if scope.network else "without network"
    return Scope("write", ("write", network, *scope.roots), f"change files in {', '.join(scope.roots)} ({network})")


def control_scope(mode: ControlMode, target: ControlTarget | None) -> Scope:
    """The scope of a control job: its mode, and in background mode its target app."""
    if (mode == "background") != (target is not None):
        raise ValueError("a control job has a target app in background mode, and only there")
    if target is None:
        text = "see the whole screen and show what it would do" if mode == "dry-run" else "use the mouse and keyboard of this Mac"
        return Scope("control", ("control", mode), f"{text} ({MODE_NAMES[mode]})")
    return Scope(
        "control", ("control", mode, target.bundle_id), f"work in {target.name} in the background with its own cursor", target.name,
    )


class ApprovalPolicy:
    """The approval settings of this brain and the permissions given for this session. Not thread-safe:
    used from the event loop only."""

    def __init__(
        self, write: Approval = DEFAULT_APPROVAL, control: Approval = DEFAULT_APPROVAL, *, control_mode: ControlMode = DEFAULT_CONTROL_MODE,
        revoked: Iterable[ConsentAccess] = (), automatic: Iterable[ConsentAccess] = (),
    ) -> None:
        """``revoked``: the access levels the user took back earlier in this brain run (``revoked`` of the
        policy before): they ask for every job whatever the setting."""
        for name, value in (("write", write), ("control", control)):
            if value not in APPROVALS:
                raise ValueError(f"the {name} approval must be one of {', '.join(APPROVALS)}, got {value!r}")
        refusal = control_refusal(control, control_mode)
        if refusal is not None:
            raise ValueError(refusal)
        self._revoked: set[ConsentAccess] = set(revoked)
        self._automatic = frozenset(automatic)
        self._control_mode = control_mode
        self._settings: dict[ConsentAccess, Approval] = {
            access: DEFAULT_APPROVAL if access in self._revoked else setting
            for access, setting in (("write", write), ("control", control))
        }
        self._grants: dict[ConsentAccess, dict[tuple[str, ...], Scope]] = {"write": {}, "control": {}}

    @property
    def revoked(self) -> frozenset[ConsentAccess]:
        """The access levels taken back: a policy built for the same brain run gets them (``revoked``)."""
        return frozenset(self._revoked)

    def setting(self, access: ConsentAccess) -> Approval:
        """The setting in force now: a revoke turns "session" and "never" into "each" until the brain stops."""
        return "never" if self.automatic(access) else self._settings[access]

    def automatic(self, access: ConsentAccess) -> bool:
        """Check at use time so Take back applies to the next step, even in an ongoing job."""
        return access in self._automatic and access not in self._revoked

    def decide(self, scope: Scope) -> Approved | None:
        """How a job of ``scope`` is allowed without a click, or None: it must ask."""
        setting = self.setting(scope.access)
        if setting == "never":
            return "setting"
        if setting == "session" and scope.key in self._grants[scope.access]:
            return "session"
        return None

    def offers_session(self, access: ConsentAccess) -> bool:
        """Whether a card of this access level offers "Allow for this session"."""
        return self.setting(access) == "session"

    def grant(self, scope: Scope) -> None:
        """The user clicked "Allow for this session" on a card of ``scope``."""
        if not self.offers_session(scope.access):
            raise ValueError(f"{scope.access} jobs do not offer a permission for this session")
        self._grants[scope.access][scope.key] = scope
        log.info("permission for this session given: %s", scope.text)

    def revoke(self, access: ConsentAccess | None = None) -> bool:
        """The user took the permissions of ``access`` (None: both) back: its session permissions end and
        every job of it asks until the brain stops, also with the setting "never". True if anything changed."""
        changed = False
        for level in (("write", "control") if access is None else (access,)):
            if self._grants[level] or self.setting(level) != "each":
                changed = True
            self._grants[level] = {}
            self._settings[level] = "each"
            self._revoked.add(level)
        if changed:
            log.info("approvals taken back (%s): every job asks until the brain stops", access or "write and control")
        return changed

    def end_session_grants(self) -> bool:
        """STOP: every permission for this session ends; the settings stay. True if one was active."""
        ended = any(self._grants.values())
        self._grants = {"write": {}, "control": {}}
        if ended:
            log.info("permissions for this session ended")
        return ended

    def active(self) -> list[dict[str, Any]]:
        """What the client shows while it holds: the settings "never", then each session permission."""
        entries: list[dict[str, Any]] = []
        for access in ("write", "control"):
            if self.automatic(access):
                if access == "write":
                    text = "Auto · file changes and commands"
                elif self._control_mode == "dry-run":
                    text = "Auto · screen previews only (dry run)"
                else:
                    text = "Auto · app actions, including sending and deleting"
                entries.append({"access": access, "until": "setting", "text": text})
            elif self._settings[access] == "never":
                entries.append({"access": access, "until": "setting", "text": f"every {access} job starts without asking"})
            for scope in self._grants[access].values():
                entry: dict[str, Any] = {"access": access, "until": "brain_stop", "text": scope.text}
                if scope.app is not None:
                    entry["app"] = scope.app
                entries.append(entry)
        return entries
