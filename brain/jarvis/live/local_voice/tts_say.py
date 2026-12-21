"""Text to speech with the macOS ``say`` program.

Each sentence is written to a text file in a private folder, ``say`` turns it into a 24 kHz 16-bit mono
WAVE file there, and both files are removed as soon as the audio is read, whatever happens. ``say`` runs
without a shell and with a minimal environment; cancelling a sentence kills it at once.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
import wave
from contextlib import suppress

from jarvis.live.local_voice.base import OUT_RATE, SpeechError
from jarvis.live.local_voice.proc import child_env, say_folder, stop_process
from jarvis.net_guard import shown_text

log = logging.getLogger(__name__)

SAY_PROGRAM = "/usr/bin/say"
SAY_TIMEOUT_S = 15.0  # one sentence; a guess with room for a slow first start
ERROR_LINE_CHARS = 200  # of the first line say writes to stderr when it fails
DEFAULT_VOICE = "default"  # the system voice: no -v option
LOCAL_VOICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()'-]{0,63}|(?:qwen3-tts|kokoro):[A-Za-z0-9_]{1,40}")
_VOICE_LINE = re.compile(r"^(?P<name>.+?)\s{2,}(?P<locale>[a-z]{2,3}[_-][A-Za-z0-9]+)\s+#")
_unread_logged = False


def say_command(program: str, voice: str, rate: int, wav: str, txt: str) -> list[str]:
    """The ``say`` command line for one sentence: ``-v`` unless the voice is the default, ``-r`` unless the rate is 0."""
    command = [program]
    if voice != DEFAULT_VOICE:
        command += ["-v", voice]
    if rate:
        command += ["-r", str(rate)]
    return command + ["-o", wav, "--file-format=WAVE", f"--data-format=LEI16@{OUT_RATE}", "-f", txt]


def _read_wav(path: str) -> bytes:
    try:
        with wave.open(path, "rb") as reader:
            rate, channels, width = reader.getframerate(), reader.getnchannels(), reader.getsampwidth()
            frames = reader.readframes(reader.getnframes())
    except (OSError, EOFError, wave.Error):
        raise SpeechError("say wrote no audio Jarvis can read") from None
    if rate != OUT_RATE or channels != 1:
        raise SpeechError(f"say wrote {rate} Hz, {channels} channel audio; Jarvis needs {OUT_RATE} Hz mono")
    if width != 2:
        raise SpeechError(f"say wrote {8 * width}-bit audio; Jarvis needs 16-bit")
    return frames


def _first_line(data: bytes) -> str:
    lines = data.decode("utf-8", errors="replace").strip().splitlines()
    return (shown_text(lines[0], ERROR_LINE_CHARS) if lines else "") or "no message"


class SaySpeech:
    """The ``say`` engine: one ``say`` process per sentence."""

    engine = "say"
    out_rate = OUT_RATE

    def __init__(self, voice: str, rate: int, program: str = SAY_PROGRAM) -> None:
        self.voice = voice
        self.rate = rate
        self.program = program
        self._count = 0
        self._folder: str | None = None

    async def load(self) -> None:
        if not (os.path.isfile(self.program) and os.access(self.program, os.X_OK)):
            raise SpeechError("the say program is not on this computer (it comes with macOS)")

    def _files_folder(self) -> str:
        """This engine's own folder inside the process's private folder, made at first use."""
        if self._folder is None or not os.path.isdir(self._folder):
            self._folder = tempfile.mkdtemp(prefix="say-", dir=say_folder())
        return self._folder

    async def synthesize(self, text: str) -> bytes:
        """PCM16 LE mono at 24 kHz for one sentence. Cancelling kills ``say`` and removes its files."""
        folder = self._files_folder()
        self._count += 1
        txt = os.path.join(folder, f"s{self._count}.txt")
        wav = os.path.join(folder, f"s{self._count}.wav")
        proc: asyncio.subprocess.Process | None = None
        try:
            with open(txt, "w", encoding="utf-8") as file:
                file.write(text)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *say_command(self.program, self.voice, self.rate, wav, txt),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                    env=child_env(folder),
                )
            except OSError as exc:
                raise SpeechError(f"say could not start ({type(exc).__name__})") from None
            try:
                async with asyncio.timeout(SAY_TIMEOUT_S):
                    _, err = await proc.communicate()
            except TimeoutError:
                raise SpeechError(f"say took longer than {SAY_TIMEOUT_S:g} s for one sentence") from None
            if proc.returncode != 0:
                raise SpeechError(f"say failed: {_first_line(err)}")
            return _read_wav(wav)
        finally:
            if proc is not None:
                await stop_process(proc)
            for path in (txt, wav):
                with suppress(FileNotFoundError):
                    os.remove(path)

    async def close(self) -> None:
        """Remove this engine's folder."""
        if self._folder is not None:
            shutil.rmtree(self._folder, ignore_errors=True)
            self._folder = None


async def list_say_voices(program: str = SAY_PROGRAM, timeout_s: float = 3.0) -> tuple[str, ...]:
    """The voice names ``say -v ?`` lists, in order, without duplicates or names Jarvis cannot use.

    Empty when the program is missing, fails or takes longer than ``timeout_s``.
    """
    global _unread_logged
    if not (os.path.isfile(program) and os.access(program, os.X_OK)):
        return ()
    try:
        proc = await asyncio.create_subprocess_exec(
            program,
            "-v",
            "?",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=child_env(say_folder()),
        )
    except OSError as exc:
        log.info("say -v ? could not start (%s)", type(exc).__name__)
        return ()
    try:
        async with asyncio.timeout(timeout_s):
            out, _ = await proc.communicate()
    except TimeoutError:
        log.info("say -v ? did not answer within %g s", timeout_s)
        return ()
    finally:
        await stop_process(proc)
    if proc.returncode != 0:
        log.info("say -v ? failed (exit %s)", proc.returncode)
        return ()
    names: list[str] = []
    unread = 0
    for line in out.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        match = _VOICE_LINE.match(line)
        if match is None:
            unread += 1
            continue
        name = match.group("name").strip()
        if LOCAL_VOICE_NAME.fullmatch(name) is not None and name not in names:
            names.append(name)
    if unread and not _unread_logged:
        _unread_logged = True
        log.info("say -v ?: lines Jarvis cannot read: %d", unread)
    return tuple(names)
