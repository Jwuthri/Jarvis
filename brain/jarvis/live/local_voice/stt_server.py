"""Speech to text through a transcription server on this Mac, such as whisper.cpp's ``whisper-server``.

Each utterance goes as a WAV file in an OpenAI-style multipart request to the server's transcription
address, which must be on this Mac's loopback address. The answer is JSON holding ``text``.
"""

from __future__ import annotations

import io
import json
import wave
from collections.abc import Sequence

from jarvis.live.local_voice.base import IN_RATE, SpeechError
from jarvis.net_guard import LocalUrl, check_local_url
from jarvis.providers import local_http
from jarvis.providers.local_http import LocalHttpError

LOAD_TIMEOUT_S = 15.0
CHECK_TIMEOUT_S = 1.0
CONNECT_TIMEOUT_S = 2.0
READ_TIMEOUT_S = 60.0
DEFAULT_MODEL = "whisper-1"  # whisper.cpp ignores the model field; OpenAI-style servers want one
PROMPT_MAX_CHARS = 500


def wav_bytes(pcm: bytes, rate: int = IN_RATE) -> bytes:
    """``pcm`` (PCM16 LE mono) as a WAV file."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(pcm)
    return buffer.getvalue()


def primary_language(language: str) -> str:
    """The primary subtag of a BCP-47 tag, as Whisper-style engines take it: "en-US" -> "en"."""
    return language.split("-")[0].lower()


class ServerSpeech:
    """The ``whisper-server`` engine: a transcription server on this Mac."""

    engine = "whisper-server"
    load_timeout_s = LOAD_TIMEOUT_S

    def __init__(self, url: str, model: str) -> None:
        self.url = url
        self.model = model

    def _target(self) -> LocalUrl:
        """The checked address, for messages. No name is looked up here: ``local_http`` does that off the event loop."""
        try:
            return check_local_url(self.url, resolve=False)
        except ValueError as exc:
            raise SpeechError(str(exc)) from None

    @staticmethod
    def _no_server(where: str) -> SpeechError:
        return SpeechError(
            f"no speech-to-text server answers at {where}: start whisper-server (see the README, Try it on your Mac)"
        )

    async def load(self) -> None:
        """Check that a server listens at the address. Nothing is kept, so a second call checks again."""
        target = self._target()
        try:
            await local_http.tcp_check(self.url, timeout_s=CHECK_TIMEOUT_S)
        except LocalHttpError:
            raise self._no_server(target.where) from None

    async def transcribe(self, pcm: bytes, *, language: str, vocabulary: Sequence[str]) -> str:
        target = self._target()
        fields = {
            "model": self.model or DEFAULT_MODEL,
            "language": primary_language(language),
            "response_format": "json",
            "temperature": "0",
        }
        if vocabulary:
            fields["prompt"] = ", ".join(vocabulary)[:PROMPT_MAX_CHARS]
        body, content_type = local_http.multipart(fields, {"file": ("audio.wav", "audio/wav", wav_bytes(pcm))})
        try:
            response = await local_http.request(
                "POST",
                self.url,
                body=body,
                headers={"Content-Type": content_type, "Accept": "application/json"},
                connect_timeout_s=CONNECT_TIMEOUT_S,
                read_timeout_s=READ_TIMEOUT_S,
            )
        except LocalHttpError as exc:
            if exc.kind == "refused":
                raise self._no_server(target.where) from None
            raise SpeechError(str(exc)) from None
        if response.status >= 400:
            raise SpeechError(f"the speech-to-text server at {target.where} answered HTTP {response.status}")
        text = _answer_text(response.body)
        if text is None:
            raise SpeechError(
                f'the speech-to-text server at {target.where} did not answer with JSON {{"text": ...}}: '
                "is it a whisper server?"
            )
        return text

    async def close(self) -> None:
        """Nothing to close: each request opens its own connection."""


def _answer_text(body: bytes) -> str | None:
    try:
        answer = json.loads(body)
    except ValueError:
        return None
    if not isinstance(answer, dict) or not isinstance(answer.get("text"), str):
        return None
    return answer["text"]
