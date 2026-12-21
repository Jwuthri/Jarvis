"""Speech to text through the Apple speech helper, a program of the Mac app that recognises on device.

The brain starts the helper as ``<path> --rate 16000 --language <BCP-47 tag>`` with a minimal
environment and talks to it over its standard input and output (the protocol is written out in
``tests/fixtures/fake_speech_helper.py``, the reference helper):

- brain to helper: one JSON object per line; an ``audio`` line is followed at once by exactly
  ``bytes`` raw bytes of PCM16 LE mono audio. ``end`` asks for the text of an utterance, ``cancel``
  drops it.
- helper to brain: one JSON object per line: ``ready`` once at start (with ``on_device`` true, or the
  brain refuses the helper), then one ``final`` or one ``error`` per ``end``. An error with a null id
  is fatal, and the helper then exits.

Before every start the brain checks that the helper file is a regular executable that only this user
(or root) can change, and that no folder on the way to it lets another user swap it; then it logs the
helper's SHA-256. The helper's standard error is for diagnostics: it is
logged until ``ready`` and after the helper ends by itself; while it runs, and while Jarvis stops it,
only the number of lines is kept.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import grp
import logging
import os
import stat
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from jarvis.live.local_voice.base import IN_RATE, SpeechError
from jarvis.live.local_voice.proc import child_env, say_folder, stop_process
from jarvis.live.local_voice.stt_mlx import SharedLoad
from jarvis.net_guard import shown_text

log = logging.getLogger(__name__)

LOAD_TIMEOUT_S = 15.0
READY_TIMEOUT_S = 10.0  # the helper's ready line must come this soon after the start
FINAL_TIMEOUT_S = 15.0  # the answer to an utterance must come this soon after its end
EXIT_WAIT_S = 1.0  # a helper exits this soon after its standard input closes
STDERR_WAIT_S = 1.0  # how long a stopping helper's last diagnostics are read
AUDIO_CHUNK_BYTES = 1_048_576  # the most audio bytes in one audio message
MAX_UTTERANCE_S = 30
LINE_LIMIT = 64 * 1024
STDERR_MAX_CHARS = 300
MESSAGE_MAX_CHARS = 200
HELPER_ENGINES = ("speech-analyzer", "sf-speech")
NO_HELPER = "no Apple speech helper is set: start Jarvis from the Mac app, or give --speech-helper PATH"
MAX_LINKS = 32  # symbolic links followed on the way to the helper


def helper_problem(path: str) -> str | None:
    """Why the helper at ``path`` may not run, or None. Cheap and synchronous: no process is started."""
    if not path:
        return NO_HELPER
    not_executable = f"the speech helper {path} is not an executable file"
    if not os.path.isabs(path):
        return not_executable
    try:
        info = os.lstat(path)
    except OSError:
        return not_executable
    if stat.S_ISLNK(info.st_mode):
        return f"the speech helper {path} is a symbolic link: give the real path"
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
        return not_executable
    if info.st_uid not in (os.getuid(), 0):
        return f"the speech helper {path} belongs to another user"
    if info.st_mode & 0o022:
        return f"the speech helper {path} can be changed by other users: fix its permissions"
    try:
        return _path_problem(path)
    except OSError:
        return not_executable


def _admin_gid() -> int | None:
    """The group of the Mac's administrators, who can act as root anyway; None elsewhere."""
    if sys.platform != "darwin":
        return None
    try:
        return grp.getgrnam("admin").gr_gid
    except KeyError:
        return None


def _path_problem(path: str) -> str | None:
    """Why another user could swap the helper through a folder on the way to it, or None.

    Walks from ``/`` to the file one entry at a time, following each symbolic link as the system does,
    so both a link and the folders it points into are checked. Every entry on the way must belong to this
    user or root. The helper's own folder must not be writable by others at all. A folder above it that
    others can write lets them rename the entry in it, so it is refused unless it has the sticky bit (then
    only the entry's owner can rename it) or only the administrators' group can write it, as /Applications
    on a Mac.
    """
    uid = os.getuid()
    admin = _admin_gid()
    pending = list(reversed(path.split("/")))
    folder = "/"
    links = 0
    while pending:
        name = pending.pop()
        if name in ("", "."):
            continue
        if name == "..":
            folder = os.path.dirname(folder)
            continue
        own_folder = not pending  # the last entry is the helper itself, which is no link
        folder_info = os.lstat(folder)
        entry = os.path.join(folder, name)
        info = os.lstat(entry)
        for owned in ((folder, folder_info), (entry, info)):
            if owned[1].st_uid not in (uid, 0):
                return f"the speech helper {path} lies in a folder of another user: {owned[0]}"
        if own_folder and folder_info.st_mode & 0o022:
            return f"the speech helper {path} can be changed by other users: fix its permissions"
        writable = folder_info.st_mode & 0o022 and not folder_info.st_mode & stat.S_ISVTX
        admins_only = admin is not None and folder_info.st_gid == admin and not folder_info.st_mode & 0o002
        if writable and not admins_only:
            return f"the speech helper {path} lies in {folder}, which other users can change: fix its permissions"
        if stat.S_ISLNK(info.st_mode):
            links += 1
            if links > MAX_LINKS:
                return f"the speech helper {path} has too many symbolic links on its way"
            target = os.readlink(entry)
            if target.startswith("/"):
                folder = "/"
            pending.extend(reversed(target.split("/")))
            continue
        folder = entry
    return None


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _line(message: dict[str, Any]) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"


def _parsed(line: bytes) -> dict[str, Any] | None:
    try:
        message = json.loads(line)
    except ValueError:
        return None
    return message if isinstance(message, dict) else None


@dataclass(eq=False)
class _Child:
    """One run of the helper."""

    proc: asyncio.subprocess.Process
    stderr_task: asyncio.Task[None] | None = None
    quiet: bool = False  # True from ready until the helper ends: stderr lines are counted, not logged
    counted: int = 0
    stopped: bool = False


class HelperSpeech:
    """The ``apple-speech`` engine: the Mac app's speech helper, one utterance at a time."""

    engine = "apple-speech"
    load_timeout_s = LOAD_TIMEOUT_S

    def __init__(self, path: str, language: str) -> None:
        self.path = path
        self.language = language
        self._load = SharedLoad(self._start)
        self._child: _Child | None = None
        self._exchange = asyncio.Lock()
        self._count = 0

    async def load(self) -> None:
        """Start the helper and wait for its ready line; nothing to do while it runs."""
        child = self._child
        if child is not None and child.proc.returncode is None:
            return
        if child is not None:
            await self._stop(child, ended=True)
        await self._load()

    async def _start(self) -> None:
        problem = helper_problem(self.path)
        if problem is not None:
            raise SpeechError(problem)
        log.info("speech helper: %s sha256 %s", self.path, await asyncio.to_thread(_sha256, self.path))
        try:
            proc = await asyncio.create_subprocess_exec(
                self.path,
                "--rate",
                str(IN_RATE),
                "--language",
                self.language,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=child_env(say_folder()),
                limit=LINE_LIMIT + 1,
            )
        except OSError as exc:
            raise SpeechError(f"the speech helper {self.path} could not start ({type(exc).__name__})") from None
        child = _Child(proc)
        child.stderr_task = asyncio.get_running_loop().create_task(self._read_stderr(child))
        started = False
        try:
            await self._handshake(child)
            started = True
        finally:
            if not started:
                await self._stop(child)
        self._child = child

    async def _handshake(self, child: _Child) -> None:
        assert child.proc.stdout is not None
        try:
            async with asyncio.timeout(READY_TIMEOUT_S):
                line = await child.proc.stdout.readline()
        except TimeoutError:
            raise SpeechError(f"the speech helper did not say it was ready within {READY_TIMEOUT_S:g} s") from None
        except ValueError:
            raise SpeechError("the speech helper sent a line longer than 64 KiB") from None
        if not line:
            raise await self._ended(child)
        message = _parsed(line)
        if message is not None and message.get("type") == "error" and message.get("id") is None:
            raise SpeechError(self._sentence(message))
        if message is None or message.get("type") != "ready":
            raise SpeechError("the speech helper did not start with a ready line")
        if message.get("on_device") is not True:
            raise SpeechError("the speech helper does not promise to recognise on this Mac, so Jarvis does not use it")
        engine = message.get("engine")
        if engine not in HELPER_ENGINES:
            raise SpeechError(f"the speech helper named an engine Jarvis does not know: {shown_text(engine, 40)}")
        child.quiet = True
        log.info(
            "speech helper: ready (%s, %s, on device by its own report)", engine, shown_text(message.get("locale"), 40)
        )

    async def _read_stderr(self, child: _Child) -> None:
        assert child.proc.stderr is not None
        while True:
            try:
                line = await child.proc.stderr.readline()
            except ValueError:
                line = b"(a line too long to show)"
            if not line:
                return
            if child.quiet:
                child.counted += 1
            else:
                log.info("speech helper: %s", shown_text(line, STDERR_MAX_CHARS))

    async def _stop(self, child: _Child, *, gently: bool = False, ended: bool = False) -> None:
        """End this run of the helper (once): close its input, give it ``EXIT_WAIT_S`` when ``gently``,
        then kill and reap it, read its last diagnostics and log how it ended. ``ended`` means the helper
        stopped by itself: its last diagnostics are logged, as they may say why."""
        if child.stopped:
            return
        child.stopped = True
        if ended:
            child.quiet = False
        if self._child is child:
            self._child = None
        self._load.reset()
        proc = child.proc
        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
        if gently and proc.returncode is None:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(EXIT_WAIT_S):
                    await proc.wait()
        await stop_process(proc)
        if child.stderr_task is not None:
            try:
                async with asyncio.timeout(STDERR_WAIT_S):
                    await child.stderr_task
            except TimeoutError:
                child.stderr_task.cancel()
        log.info("speech helper: stopped (exit %s), %d stderr lines while running", proc.returncode, child.counted)

    async def _ended(self, child: _Child) -> SpeechError:
        await self._stop(child, ended=True)
        return SpeechError(f"the speech helper stopped (exit {child.proc.returncode})")

    def _sentence(self, message: dict[str, Any]) -> str:
        """The sentence shown for an error message of the helper."""
        code = message.get("code")
        language = self.language
        if code == "not_authorized":
            return (
                "Speech recognition is not allowed for Jarvis: allow it in "
                "System Settings > Privacy & Security > Speech Recognition"
            )
        if code == "no_on_device":
            return f"this Mac cannot recognise {language} on device"
        if code == "locale_unsupported":
            return f"Apple speech does not support {language}"
        if code == "assets_missing":
            return f"Apple's speech model for {language} is not installed: install it from the Mac app (Settings > Voice)"
        text = shown_text(message.get("message"), MESSAGE_MAX_CHARS)
        return text or f"the speech helper failed ({shown_text(code, 40) or 'no code'})"

    async def transcribe(self, pcm: bytes, *, language: str, vocabulary: Sequence[str]) -> str:
        """The text of one utterance. The helper was started for this engine's language; it takes no
        vocabulary. Cancelling sends ``cancel`` for the utterance."""
        if len(pcm) > MAX_UTTERANCE_S * IN_RATE * 2:
            raise SpeechError(f"the speech helper takes at most {MAX_UTTERANCE_S} s of speech at once")
        async with self._exchange:
            await self.load()
            child = self._child
            assert child is not None
            self._count += 1
            uid = f"u-{self._count}"
            try:
                await self._send(child, uid, pcm)
                return await self._answer(child, uid)
            except asyncio.CancelledError:
                stdin = child.proc.stdin
                if stdin is not None and not stdin.is_closing():
                    stdin.write(_line({"type": "cancel", "id": uid}))
                raise

    async def _send(self, child: _Child, uid: str, pcm: bytes) -> None:
        stdin = child.proc.stdin
        assert stdin is not None
        try:
            for start in range(0, len(pcm), AUDIO_CHUNK_BYTES):
                chunk = pcm[start : start + AUDIO_CHUNK_BYTES]
                stdin.write(_line({"type": "audio", "id": uid, "bytes": len(chunk)}) + chunk)
                await stdin.drain()
            stdin.write(_line({"type": "end", "id": uid}))
            await stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            raise await self._ended(child) from None

    async def _answer(self, child: _Child, uid: str) -> str:
        stdout = child.proc.stdout
        assert stdout is not None
        try:
            async with asyncio.timeout(FINAL_TIMEOUT_S):
                while True:
                    line = await stdout.readline()
                    if not line:
                        raise await self._ended(child)
                    message = _parsed(line)
                    if message is None:
                        await self._stop(child)
                        raise SpeechError("the speech helper sent a line Jarvis cannot read")
                    kind, mid = message.get("type"), message.get("id")
                    if kind == "error" and mid is None:
                        await self._stop(child)
                        raise SpeechError(self._sentence(message))
                    if mid != uid:
                        continue  # a late answer to an utterance that was cancelled
                    if kind == "final" and isinstance(message.get("text"), str):
                        return message["text"]
                    if kind == "error":
                        raise SpeechError(self._sentence(message))
                    await self._stop(child)
                    raise SpeechError("the speech helper sent a line Jarvis cannot read")
        except TimeoutError:
            await self._stop(child)
            raise SpeechError(f"the speech helper did not answer in {FINAL_TIMEOUT_S:g} s") from None
        except ValueError:
            await self._stop(child)
            raise SpeechError("the speech helper sent a line longer than 64 KiB") from None

    async def close(self) -> None:
        """Close the helper's input, so it exits; it is killed when it has not ended within 1 s."""
        child = self._child
        if child is not None:
            await self._stop(child, gently=True)
