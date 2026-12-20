"""Gemini Live API (``BidiGenerateContent``) codec: client message encoders and a stateful server message decoder.

Pure code: no I/O and no ``google.genai`` import. Encoders return the wire JSON of the Live API
(camelCase keys, media as base64), so tests and the synthetic fixtures read like the documentation.
``sdk_call`` turns one such message into the ``google-genai`` session method and keyword arguments
that send it, because the adapter talks to the service only through the SDK (the API key would
otherwise have to be put in the WebSocket URL by our code). ``Decoder`` turns server messages into
``jarvis.live.base`` events and keeps the per-connection state the adapter needs.

Documentation read on 2026-12-19 (the only sources; nothing here was recorded from the service):

- https://aistudio.google.com/docs/live-api (overview; formerly ai.google.dev/gemini-api/docs/live-api)
- https://aistudio.google.com/docs/live-api/capabilities
- https://aistudio.google.com/docs/live-api/tools
- https://aistudio.google.com/docs/live-api/session-management
- https://aistudio.google.com/docs/live-api/get-started-websocket
- https://aistudio.google.com/api-reference/live (BidiGenerateContent message reference)
- https://aistudio.google.com/api-reference/caching (FunctionResponse.scheduling, MediaResolution, Part)
- https://aistudio.google.com/docs/models and https://aistudio.google.com/docs/changelog (model ids, dates)
- https://docs.cloud.google.com/vertex-ai/generative-ai/docs/live-api (Vertex AI model list)
- https://pypi.org/project/google-genai/#history and the python-genai CHANGELOG.md (SDK versions)

Confirmed in that documentation:

- Models (changelog): ``gemini-live-1`` reached GA on 2026-12-16 on BidiGenerateContent and the
  Live Interactions API; ``gemini-4-live`` was released on 2026-12-02 and "remains active for
  existing BidiGenerateContent integrations"; ``gemini-3.8-live`` reached GA on 2026-09-15.
  ``gemini-live-duplex-1`` (2026-12-16, v1beta) is full duplex on the Live Interactions API only and
  sends no interruption event, so it does not fit this turn-based adapter. The Vertex AI Live API
  page lists ``gemini-3.8-live`` as its newest conversational model and lists neither
  ``gemini-live-1`` nor ``gemini-4-live`` (and ``gemini-4-live`` returned 404 on Vertex for the
  user's project on 2026-12-18, report 2026-12-18-live-api-access-probe).
- Audio: input raw 16-bit little-endian PCM at 16 kHz (``audio/pcm;rate=16000``), output 24 kHz.
  Video: individual JPEG or PNG frames at most 1 per second, sent as ``realtimeInput.video``.
- ``clientContent`` is appended to the history in order and "interrupts any active generation";
  ``turnComplete: true`` starts generation. Turn roles are only "user" and "model".
- On an interruption "only the information already sent to the client is retained in the session
  history", and ``serverContent.interrupted`` tells the client to clear the audio it holds. There is
  no message that truncates, deletes or edits history.
- Tool responses carry ``scheduling`` INTERRUPT, WHEN_IDLE (the default) or SILENT, for NON_BLOCKING
  functions only, and on gemini-live-1 and gemini-4-live only at thinking level MINIMAL (their
  default). ``toolCallCancellation`` carries ``ids``.
- Session resumption: ``sessionResumptionUpdate{newHandle, resumable}``; ``resumable`` is false
  during function calls and generation. Handles last 2 h on gemini-4-live and earlier; on
  gemini-live-1 the state lasts up to 24 h and is evicted after 1 h with no client. Connections last
  about 60 min on gemini-live-1 and gemini-4-live (``goAway`` at about 57 min), about 10 min on
  earlier conversational models. Without context window compression an audio-plus-video session
  ends after 2 minutes, so compression is always configured. The server closes a connection that
  gets no ``realtimeInput`` or ``clientContent`` for 120 s after setup (code 1008, no goAway).
- Proactive audio is always on for gemini-live-1 and gemini-4-live (``proactiveAudio: false`` is an
  error), so the model may not answer a turn at all.

Assumptions (not confirmed by the documentation; the smoke test tests/live/gemini_smoke.py checks them):

- A1 ``voiceActivity{type: ACTIVITY_START|ACTIVITY_END}`` is sent by these models with automatic
  activity detection; it is the only source of SpeechStarted and SpeechStopped. Without it the
  session cannot detect a barge-in over audio the model has finished generating.
- A2 ``inputTranscription.text`` and ``outputTranscription.text`` are increments, not the text so far.
- A3 ``turnComplete`` ends every model turn, after ``generationComplete`` (no playback reporting is
  configured), and also follows an ``interrupted`` turn; a turn the model declines ends with a
  ``turnComplete`` that carries no output. Output transcript text that arrives after its turn
  ended, while no reply is expected, is taken as that turn's lagging tail (counted in
  ``Decoder.late_transcripts``); while a reply is expected it starts the new turn.
- A4 A ``clientContent`` with ``turnComplete: false`` adds text without starting a response, also
  mid-session, and cancels the running generation (the reference says client content interrupts it).
- A5 Each ``usageMetadata`` reports one generation, so the session may sum them.
- A6 ``audioStreamEnd`` ends the user's turn in progress at once.
- A7 The model reads "[brain note]" lines (user-role client content written by the brain, never by
  the user) as corrections and does not answer them; what it does with them is not measured.
- A8 Output audio parts are ``audio/pcm`` at 24 kHz when the mime type names no rate.
- A9 ``functionDeclarations[].parametersJsonSchema`` accepts the brain's JSON schemas (they use
  ``additionalProperties``, which the OpenAPI-style ``parameters`` schema does not have).
- A10 The heard-word estimate (``openai_codec.heard_words``, measured on OpenAI voices) holds for
  Gemini voices; it errs towards fewer words.
- A12 A ``toolCall`` is part of the model turn that is running, or opens one; a turn of calls alone
  ends with ``turnComplete`` or, failing that, is over when the reply wait runs out. The tools page
  shows no message sequence around a call.
- A13 An expired or unknown resumption handle makes the setup close with 1007 or 1008 (refused),
  not 1006 or 1011 (transient): the reference lists no code for it. A 1008 is retried once with the
  same handle, since it is also the documented code of "a duplicate session on the same resumption
  handle", which a reconnect can meet while the old connection is still closing.
- A14 A resumed session holds exactly the state of its handle: every turn that had ended when the
  handle arrived, and nothing after it. The session-management page does not describe that state.

Changes after review (2026-12-19): tool calls join or open a turn (A12); setup failures are told
apart by close code (``setup_refused``, A13); audio responses saved in a handle stay cuttable after a
resumed reconnect (A14); ``handle_stale`` marks a handle the conversation has moved past;
``DEFAULT_VOICE``.
"""

from __future__ import annotations

import base64
import re
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from typing import Any, Literal

from jarvis.live import openai_codec
from jarvis.live.base import (
    AudioOut,
    Error,
    Idle,
    Interrupted,
    LiveEvent,
    Ready,
    ResponseDone,
    ResumeToken,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    ToolCall,
    ToolCancel,
    ToolScheduling,
    Transcript,
    Usage,
)

IN_RATE = 16000  # Hz of PCM16 mono the model takes natively
OUT_RATE = 24000  # Hz of PCM16 mono the model speaks
AUDIO_IN_MIME = f"audio/pcm;rate={IN_RATE}"
IMAGE_MIME = "image/jpeg"
_JPEG_MAGIC = b"\xff\xd8\xff"

# The heard-word estimate is shared with the OpenAI codec, which counts samples at its own rate.
assert openai_codec.RATE == OUT_RATE, "heard_words counts samples at 24 kHz"

Platform = Literal["developer", "vertex"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelProfile:
    """What the adapter needs to know about one Live model id; nothing is assumed Gemini-wide."""

    model: str
    platforms: tuple[Platform, ...]  # where the documentation lists it
    max_connection_s: int  # documented connection lifetime
    thinking_level: str | None  # sent as thinkingConfig.thinkingLevel; None: the model takes no thinking level


# Tool scheduling needs thinking level MINIMAL on gemini-live-1 and gemini-4-live, so it is sent explicitly.
MODELS: dict[str, ModelProfile] = {
    "gemini-live-1": ModelProfile(model="gemini-live-1", platforms=("developer",), max_connection_s=3600, thinking_level="MINIMAL"),
    "gemini-4-live": ModelProfile(model="gemini-4-live", platforms=("developer",), max_connection_s=3600, thinking_level="MINIMAL"),
    "gemini-3.8-live": ModelProfile(
        model="gemini-3.8-live", platforms=("developer", "vertex"), max_connection_s=600, thinking_level=None
    ),
}
DEFAULT_MODEL = "gemini-live-1"  # newest GA turn-based Live model on the Developer API (2026-12-16)
DEFAULT_VERTEX_MODEL = "gemini-3.8-live"  # newest conversational Live model the Vertex AI page lists
# The capabilities page names Zephyr as the voice the API uses when none is configured. The adapter
# always sends a voice name, so this is the default the brain's config must give for Gemini (an
# OpenAI voice such as "marin" is not a documented Gemini preset; an unsupported voice closes with 1007).
DEFAULT_VOICE = "Zephyr"

# Session setup failures (API reference, WebSocket close code table, read 2026-12-19): 1007 is
# INVALID_ARGUMENT or FAILED_PRECONDITION (a bad setup field, voice or language); 1008 covers
# 401/403/404/409/412/501 (credentials, an unsupported model or region, client inactivity, "a
# duplicate session on the same resumption handle"); 1006 is a dropped transport and 1011 covers
# 429/500/503/504. HTTP statuses come from a refused WebSocket upgrade. Which code an expired or
# unknown resumption handle gets is not documented.
REFUSED_CLOSE_CODES = frozenset({1007, 1008})
DUPLICATE_SESSION_CLOSE_CODE = 1008
_TRANSIENT_HTTP = frozenset({408, 429})


def setup_refused(code: int | None) -> bool:
    """Whether a setup that failed with this close code or HTTP status was refused, not cut short.

    Refused: 1007, 1008 and HTTP 4xx other than 408 and 429; retrying the same setup is pointless,
    except 1008, which may be a duplicate session on the handle while the old connection is still
    being closed. Anything else (1006, 1011, 5xx, 429, no code at all) is transient.
    """
    if code is None:
        return False
    if code in REFUSED_CLOSE_CODES:
        return True
    return 400 <= code < 500 and code not in _TRANSIENT_HTTP

SENSITIVITIES = {
    "start": ("START_SENSITIVITY_HIGH", "START_SENSITIVITY_LOW"),
    "end": ("END_SENSITIVITY_HIGH", "END_SENSITIVITY_LOW"),
}
MEDIA_RESOLUTIONS = ("MEDIA_RESOLUTION_LOW", "MEDIA_RESOLUTION_MEDIUM", "MEDIA_RESOLUTION_HIGH")
SCHEDULING = {"interrupt": "INTERRUPT", "when_idle": "WHEN_IDLE", "silent": "SILENT"}

# Audio responses kept by number after they end, so interrupt() can still cut one that a newer
# response followed while the session waited for the client's played position.
AUDIO_RESPONSES_KEPT = 8

# Brain-written correction lines. Gemini keeps every word it sent before an interruption and has no
# way to delete or truncate history, so the adapter tells the model what the user did not hear.
NOTE_MARK = "[brain note]"
HEARD_NOTE = (
    NOTE_MARK + ' The user heard only the start of your last spoken reply: "{heard}". They did not hear '
    "the rest, so do not assume they know it. Do not answer this note."
)
NONE_HEARD_NOTE = NOTE_MARK + " The user heard none of your last spoken reply; treat it as unsaid. Do not answer this note."
DISCARDED_NOTE = (
    NOTE_MARK + " Your last reply was stopped before the user heard any of it; treat it as unsaid. Do not answer this note."
)
STOPPED_NOTE = NOTE_MARK + " The user stopped your reply. Do not answer this note."
UNHEARD_TOOLS = (
    " The tool results that reply was based on were never told to the user and may be out of date: "
    "if the user asks again, call the tool again."
)
TOOLS_NOTE = (
    NOTE_MARK + " The user stopped you before you told them your latest tool results; they may be out of date: "
    "if the user asks again, call the tool again. Do not answer this note."
)
# Closes a call the model made in a reply that was discarded, so the call does not stay open.
DISCARDED_CALL_RESULT = {"cancelled": True, "reason": "the reply that made this call was stopped before the user heard it"}

# Server content fields that carry nothing the adapter forwards (counted in Decoder.ignored_fields).
IGNORED_CONTENT = frozenset(
    {"interimInputTranscription", "groundingMetadata", "urlContextMetadata", "waitingForInput", "interactionStatus", "turnCompleteReason"}
)

_SECRET_PATTERN = re.compile(r"AIza[0-9A-Za-z_\-]{20,}|(?<=[?&]key=)[^&\s]+|(?<=access_token=)[^&\s]+|\beyJ[A-Za-z0-9_\-.]+")
_DURATION = re.compile(r"^(\d+(?:\.\d+)?)s$")


def redact(text: str) -> str:
    """Replace anything shaped like a Google API key, a key or token URL parameter, or a JWT."""
    return _SECRET_PATTERN.sub("<redacted>", text)


def profile(model: str, platform: Platform) -> ModelProfile:
    """The profile of ``model``; ValueError for a model this adapter does not know or the platform does not serve."""
    found = MODELS.get(model)
    if found is None:
        raise ValueError(f"unknown Gemini Live model {model!r}; supported: {', '.join(MODELS)}")
    if platform not in found.platforms:
        raise ValueError(f"{model} is not documented on the {platform} platform (only {', '.join(found.platforms)})")
    return found


def parse_duration_s(value: Any) -> float:
    """Seconds from a protobuf JSON duration such as "57s" or "1.5s"."""
    if isinstance(value, str) and (match := _DURATION.match(value.strip())):
        return float(match.group(1))
    raise ValueError(f"not a duration: {value!r}")


# ---- connection config -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Vad:
    """``realtimeInput.automaticActivityDetection``. Options left as None are not sent: the server's defaults apply."""

    start_sensitivity: str | None = None  # START_SENSITIVITY_HIGH (server default) or START_SENSITIVITY_LOW
    end_sensitivity: str | None = None  # END_SENSITIVITY_HIGH (server default) or END_SENSITIVITY_LOW
    prefix_padding_ms: int | None = None
    silence_duration_ms: int | None = None

    def __post_init__(self) -> None:
        for name, kind in (("start_sensitivity", "start"), ("end_sensitivity", "end")):
            value = getattr(self, name)
            if value is not None and value not in SENSITIVITIES[kind]:
                raise ValueError(f"{name} must be one of {SENSITIVITIES[kind]}, got {value!r}")
        for name in ("prefix_padding_ms", "silence_duration_ms"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ValueError(f"{name} must be a non-negative integer, got {value!r}")
        if self.silence_duration_ms == 0:
            raise ValueError("silence_duration_ms must be positive")

    def to_json(self) -> dict[str, Any]:
        fields = (
            ("startOfSpeechSensitivity", self.start_sensitivity),
            ("endOfSpeechSensitivity", self.end_sensitivity),
            ("prefixPaddingMs", self.prefix_padding_ms),
            ("silenceDurationMs", self.silence_duration_ms),
        )
        return {name: value for name, value in fields if value is not None}


@dataclass(frozen=True, slots=True, kw_only=True)
class Compression:
    """``contextWindowCompression.slidingWindow``. None: the server default (trigger at 80% of the window, keep half)."""

    trigger_tokens: int | None = None
    target_tokens: int | None = None

    def __post_init__(self) -> None:
        for name in ("trigger_tokens", "target_tokens"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
        if self.trigger_tokens is not None and self.target_tokens is not None and self.target_tokens >= self.trigger_tokens:
            raise ValueError("target_tokens must be below trigger_tokens")

    def to_json(self) -> dict[str, Any]:
        window: dict[str, Any] = {}
        if self.target_tokens is not None:
            window["targetTokens"] = self.target_tokens
        out: dict[str, Any] = {"slidingWindow": window}
        if self.trigger_tokens is not None:
            out["triggerTokens"] = self.trigger_tokens
        return out


def _function_declaration(tool: dict[str, Any]) -> dict[str, Any]:
    missing = [k for k in ("name", "description", "parameters") if k not in tool]
    if missing:
        raise ValueError(f"tool declaration {tool.get('name', '?')!r} lacks {', '.join(missing)}")
    # NON_BLOCKING: the model keeps talking while a call runs, and its result takes a scheduling.
    return {
        "name": tool["name"],
        "description": tool["description"],
        "parametersJsonSchema": tool["parameters"],
        "behavior": "NON_BLOCKING",
    }


def connect_config(
    cfg: SessionConfig,
    model: ModelProfile,
    *,
    vad: Vad = Vad(),
    compression: Compression = Compression(),
    media_resolution: str | None = None,
    resume_handle: str | None = None,
) -> dict[str, Any]:
    """The session setup as a ``google-genai`` ``LiveConnectConfig`` (camelCase field names).

    The SDK wraps it into the wire ``setup`` message; ``model`` is passed separately. A
    ``sessionResumption`` entry is always present, so the server sends resumption handles; with a
    handle it resumes that session.
    """
    if cfg.model != model.model:
        raise ValueError(f"session model {cfg.model!r} does not match the backend's model {model.model!r}")
    if not cfg.voice:
        raise ValueError("voice must not be empty")
    if not cfg.language or "-" not in cfg.language:
        raise ValueError(f"language must be a BCP-47 tag such as en-US, got {cfg.language!r}")
    if media_resolution is not None and media_resolution not in MEDIA_RESOLUTIONS:
        raise ValueError(f"media_resolution must be one of {MEDIA_RESOLUTIONS}, got {media_resolution!r}")
    input_transcription: dict[str, Any] = {}
    if cfg.vocabulary:
        input_transcription["customVocabulary"] = list(cfg.vocabulary)
    resumption: dict[str, Any] = {}
    if resume_handle is not None:
        resumption["handle"] = resume_handle
    config: dict[str, Any] = {
        "responseModalities": ["AUDIO"],
        "systemInstruction": {"parts": [{"text": cfg.instructions}]},
        "speechConfig": {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": cfg.voice}},
            "languageCode": cfg.language,
        },
        "inputAudioTranscription": input_transcription,
        "outputAudioTranscription": {},
        "realtimeInputConfig": {
            "automaticActivityDetection": vad.to_json(),
            "activityHandling": "START_OF_ACTIVITY_INTERRUPTS",
        },
        "sessionResumption": resumption,
        "contextWindowCompression": compression.to_json(),
    }
    if cfg.tools:
        config["tools"] = [{"functionDeclarations": [_function_declaration(t) for t in cfg.tools]}]
    if model.thinking_level is not None:
        config["thinkingConfig"] = {"thinkingLevel": model.thinking_level}
    if media_resolution is not None:
        config["mediaResolution"] = media_resolution
    return config


# ---- client messages ----------------------------------------------------------------------------------


def audio_input(pcm: bytes) -> dict[str, Any]:
    if len(pcm) % 2:
        raise ValueError(f"PCM16 audio must have an even number of bytes, got {len(pcm)}")
    return {"realtimeInput": {"audio": {"data": base64.b64encode(pcm).decode("ascii"), "mimeType": AUDIO_IN_MIME}}}


def audio_stream_end() -> dict[str, Any]:
    """Ends the audio stream: the server flushes the audio it holds and ends the turn in progress (A6)."""
    return {"realtimeInput": {"audioStreamEnd": True}}


def video_frame(jpeg: bytes) -> dict[str, Any]:
    if not jpeg.startswith(_JPEG_MAGIC):
        raise ValueError("image is not a JPEG")
    return {"realtimeInput": {"video": {"data": base64.b64encode(jpeg).decode("ascii"), "mimeType": IMAGE_MIME}}}


def client_turns(texts: list[str], *, turn_complete: bool) -> dict[str, Any]:
    """User-role text turns. ``turn_complete`` True asks for a response; False only records them (A4)."""
    if not texts:
        raise ValueError("client content needs at least one text")
    turns = [{"role": "user", "parts": [{"text": text}]} for text in texts]
    return {"clientContent": {"turns": turns, "turnComplete": turn_complete}}


def tool_responses(results: list[tuple[str, str, dict[str, Any]]], scheduling: ToolScheduling) -> dict[str, Any]:
    """One toolResponse for ``(call_id, name, result)`` entries, all with the same scheduling."""
    if not results:
        raise ValueError("a tool response needs at least one result")
    if scheduling not in SCHEDULING:
        raise ValueError(f"unknown tool scheduling {scheduling!r}")
    return {
        "toolResponse": {
            "functionResponses": [
                {"id": call_id, "name": name, "response": result, "scheduling": SCHEDULING[scheduling]}
                for call_id, name, result in results
            ]
        }
    }


def heard_note(heard: str, *, unheard_tools: bool) -> str:
    """The correction line for a reply the user heard ``heard`` of ("" for nothing)."""
    note = HEARD_NOTE.format(heard=heard) if heard else NONE_HEARD_NOTE
    return note + (UNHEARD_TOOLS if unheard_tools and not heard else "")


def sdk_call(message: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The ``google-genai`` ``AsyncSession`` method and keyword arguments that send ``message``.

    Media data is decoded to bytes here: the SDK's pydantic types take bytes from Python values and
    decode base64 only from JSON text.
    """
    if len(message) != 1:
        raise ValueError(f"a client message has exactly one field, got {sorted(message)}")
    (kind, body), = message.items()
    if kind == "realtimeInput":
        if body.get("audioStreamEnd"):
            return "send_realtime_input", {"audio_stream_end": True}
        if "text" in body:
            return "send_realtime_input", {"text": body["text"]}
        for media in ("audio", "video"):
            if media in body:
                blob = body[media]
                return "send_realtime_input", {media: {"data": base64.b64decode(blob["data"]), "mime_type": blob["mimeType"]}}
        raise ValueError(f"realtimeInput without a known field: {sorted(body)}")
    if kind == "clientContent":
        turns = [{"role": t["role"], "parts": [{"text": p["text"]} for p in t["parts"]]} for t in body["turns"]]
        return "send_client_content", {"turns": turns, "turn_complete": body["turnComplete"]}
    if kind == "toolResponse":
        responses = [
            {"id": r["id"], "name": r["name"], "response": r["response"], "scheduling": r["scheduling"]}
            for r in body["functionResponses"]
        ]
        return "send_tool_response", {"function_responses": responses}
    raise ValueError(f"unknown client message {kind!r}")


# ---- decoder --------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Turn:
    """One model turn: the adapter's "response". It starts with the first model output after the last turn."""

    number: int | None = None  # assigned at its first audio
    samples: int = 0
    text: str = ""  # output transcription so far
    generation_complete: bool = False
    done_sent: bool = False  # ResponseDone was emitted
    ended: bool = False
    discard: bool = False  # nobody hears it: no event of it reaches the session
    cut: bool = False  # interrupt() cut it
    answers_results: bool = False  # tool results sent with a request for a reply started it
    tool_only: bool = False  # started by a toolCall and has had no other output yet
    call_wait_us: int | None = None  # the reply wait its toolCall started, ended with the turn
    saved: bool = False  # it had ended when a resumable handle arrived, so a resumed session holds it


class Decoder:
    """Turns Gemini Live server messages into LiveEvents, one connection at a time.

    Response numbers and the resumption handle continue across connections; everything else is per
    connection and reset by ``connection_lost``. Partial transcripts carry the whole text so far.

    Decoding and the interrupt methods can also produce client messages the adapter must send
    (correction notes, closing results for calls of a discarded reply); the adapter collects them
    with ``take_outgoing``. Correction notes are user-role client content, which cancels any running
    generation, so a note is held while a turn other than the one it cancels is generating and goes
    out when that turn ends.

    ``reply_wait_us`` bounds how long the decoder believes a reply is coming after the user's turn
    ended or the adapter asked for one: with proactive audio the model may answer nothing.

    A toolCall belongs to the running model turn, or starts one when none runs, so a discard covers
    a reply that opens with a call and client content waits while such a reply runs. Whether a turn
    that has made only calls ends with turnComplete is not documented: one that has had no other
    output when the reply wait runs out is taken as ended (``expire_wait``).

    ``handle_stale`` says the conversation has moved past the stored resumption handle: a model turn
    or a tool call came after it, or the server sent a non-resumable update. A session resumed with
    that handle has lost what came after it. Audio responses that had ended when a resumable handle
    arrived are kept across a resumed reconnect, so interrupt() can still cut one the client is
    still playing; a new conversation forgets them.
    """

    def __init__(self, *, reply_wait_us: int = 3_000_000) -> None:
        if reply_wait_us <= 0:
            raise ValueError("reply_wait_us must be positive")
        self.unknown_fields: dict[str, int] = defaultdict(int)  # server message fields the decoder does not know
        self.ignored_fields: dict[str, int] = defaultdict(int)  # known fields it does not forward
        self.voice_activity_seen = 0  # voiceActivity messages decoded, for the smoke test (A1)
        self.late_transcripts = 0  # output transcript pieces that came after their turn ended (A3)
        self.call_turns_expired = 0  # turns of tool calls alone that no turnComplete ended (A12)
        self.resume_handle: str | None = None
        self.handle_stale = False
        self._reply_wait_us = reply_wait_us
        self._last_number = 0
        self._saved_audio: OrderedDict[int, _Turn] = OrderedDict()  # held across a reconnect for a resumed session
        self._reset_connection("")

    def _reset_connection(self, session_id: str) -> None:
        self.session_id = session_id
        self.speaking = False
        self.last_speech_stopped_us: int | None = None
        self.go_away_s: float | None = None  # set when the server announced the end of this connection
        self._ready_sent = False
        self._current: _Turn | None = None
        self._last_turn: _Turn | None = None  # the turn that ended last, for transcript text that lags its end
        self._audio: OrderedDict[int, _Turn] = OrderedDict()
        self._waiting_since: int | None = None  # the user's turn ended or a reply was asked for
        self._idle_reported = True
        self._swallow_turn_complete = False  # the turnComplete of an interrupted turn is still due
        self._pending_calls: dict[str, str] = {}  # call_id -> name, calls without a result
        self._results_for_reply = False  # results sent with a request for a reply that no turn took yet
        self._discard_next = False
        self._mute_user = False  # the abandoned utterance's transcripts do not reach the session
        self._user_text = ""
        self._outgoing: list[dict[str, Any]] = []
        self._held_notes: list[str] = []
        self._cuts: list[tuple[int, str]] = []

    # -- state the adapter reads --

    def open_connection(self, session_id: str, *, resumed: bool = False) -> None:
        """A new connection starts; ``session_id`` is what Ready will carry (setupComplete has no id).

        ``resumed``: it resumes the stored handle, so the audio responses saved in that state stay
        reachable by number; otherwise they are forgotten. Either way the new connection's state is
        the handle's, so nothing has moved past it yet.
        """
        self._reset_connection(session_id)
        if resumed:
            self._audio = OrderedDict(self._saved_audio)
        else:
            self._saved_audio = OrderedDict()
        self.handle_stale = False

    def generating(self) -> bool:
        """A model turn is running on the server."""
        return self._current is not None and not self._current.ended

    def idle(self, now_us: int) -> bool:
        """No turn is running and no reply is expected (or the wait for one has run out)."""
        return not self.generating() and not self._waiting(now_us)

    def _waiting(self, now_us: int) -> bool:
        return self._waiting_since is not None and now_us - self._waiting_since < self._reply_wait_us

    def wait_ends_us(self) -> int | None:
        """When the wait for an expected reply runs out, or None if no reply is expected."""
        return None if self._waiting_since is None else self._waiting_since + self._reply_wait_us

    @property
    def has_open_calls(self) -> bool:
        return bool(self._pending_calls)

    @property
    def discard_pending(self) -> bool:
        return self._discard_next

    def take_outgoing(self) -> list[dict[str, Any]]:
        out, self._outgoing = self._outgoing, []
        return out

    def take_cut_transcripts(self, recv_t_us: int) -> list[Transcript]:
        cuts, self._cuts = self._cuts, []
        return [Transcript("model", text, True, number, cut=True, recv_t_us=recv_t_us) for number, text in cuts]

    # -- what the adapter tells the decoder --

    def take_call(self, call_id: str) -> bool:
        """Mark a tool call as answered. False if it is unknown, answered or cancelled."""
        return self._pending_calls.pop(call_id, None) is not None

    def reopen_call(self, call_id: str, name: str) -> None:
        """A call whose result was taken back before it was sent is open again, for one other result."""
        self._pending_calls[call_id] = name

    def reply_requested(self, now_us: int, *, results: bool) -> None:
        """A message that asks for a reply is about to be sent: the pending discard no longer applies."""
        self._waiting_since = now_us
        self._idle_reported = False
        self._discard_next = False
        self._mute_user = False
        self._results_for_reply = self._results_for_reply or results

    def replace_running(self) -> list[str]:
        """Notes that go before new input which replaces the running turn (typed text, an interrupt result).

        The new input interrupts the running generation itself. A running turn without audio was
        heard by nobody, so it is discarded and the model is told; one with audio is cut by number.
        A turn that has only made tool calls has nothing to take back: its calls are being answered.
        """
        current = self._current
        if current is None or current.ended or current.number is not None or current.discard or current.tool_only:
            return []
        current.discard = True
        return [DISCARDED_NOTE + (UNHEARD_TOOLS if current.answers_results else "")]

    def interrupt_events(self, played_ms: int, response: int | None, now_us: int, *, recorded: bool = False) -> list[dict[str, Any]]:
        """Client messages that stop response ``response`` and correct what the model holds of it.

        Gemini keeps everything it sent and cannot delete it, so the heard words are estimated
        (``heard_words``), reported with ``Transcript(cut=True)``, and the model gets a correction
        note. If the response is still generating the note goes out at once and cancels it; if a
        newer turn is generating, the note waits until that turn ends, so it is never cancelled.
        Each response is cut once; an unknown number gives nothing. ``response=None`` discards, see
        ``discard_unheard``; ``recorded`` says the adapter recorded held results without a reply.
        """
        if played_ms < 0:
            raise ValueError(f"played_ms must be >= 0, got {played_ms}")
        if response is None:
            return self.discard_unheard(now_us, recorded=recorded)
        target = self._audio.get(response)
        if target is None or target.cut:
            return []
        played = played_ms * OUT_RATE // 1000
        if target.generation_complete and played >= target.samples:
            return []  # heard in full: nothing to correct
        target.cut = True
        heard = openai_codec.heard_words(target.text, played, target.samples, whole=target.generation_complete)
        assert target.number is not None
        self._cuts.append((target.number, heard))
        note = heard_note(heard, unheard_tools=target.answers_results)
        if target is self._current and not target.ended:
            return [client_turns([note], turn_complete=False)]  # cancels it
        return self._note(note)

    def discard_unheard(self, now_us: int, *, recorded: bool) -> list[dict[str, Any]]:
        """Stop output nobody heard; see LiveBackend.interrupt with ``response=None``.

        A running turn without audio is discarded (its later events are dropped) and cancelled with
        a note; one with audio is cancelled with STOPPED_NOTE and later cut by number. If a reply is
        expected (the user's turn ended, or the adapter asked for one) the next turn is discarded
        when it starts. An utterance the server is still hearing is ended with audioStreamEnd and its
        transcripts are muted; its reply is discarded the same way. Gemini keeps whatever it already
        generated or heard, so the model is told instead (a deviation from the base contract).
        """
        out: list[dict[str, Any]] = []
        # Results that went out for a reply no turn has taken yet, or that the adapter just recorded
        # without a reply: the user will hear nothing generated from them.
        unheard_tools = recorded or self._results_for_reply
        current = self._current
        running = current is not None and not current.ended
        if current is not None and running:
            if current.number is None:
                if not current.discard:
                    current.discard = True
                    tools = unheard_tools or current.answers_results
                    out.append(client_turns([DISCARDED_NOTE + (UNHEARD_TOOLS if tools else "")], turn_complete=False))
                    unheard_tools = False  # told
            else:
                out.append(client_turns([STOPPED_NOTE], turn_complete=False))
        if (not running and self._waiting(now_us)) or self.speaking:
            # The reply about to start takes the results, and its discard note tells the model.
            self._discard_next = True
            self._results_for_reply = unheard_tools
        elif unheard_tools:
            self._results_for_reply = False
            out.extend(self._note(TOOLS_NOTE))
        if self.speaking:
            self._mute_user = True
            self._user_text = ""
            out.append(audio_stream_end())
        return out

    def _note(self, text: str) -> list[dict[str, Any]]:
        """A correction note now, or held while a turn is generating (client content would cancel it)."""
        if self.generating():
            self._held_notes.append(text)
            return []
        return [client_turns([text], turn_complete=False)]

    def connection_lost(self, recv_t_us: int, undelivered_calls: tuple[str, ...] = ()) -> list[LiveEvent]:
        """Close open state after a dropped connection.

        A turn emitting audio ends with ResponseDone for what was sent. Open calls are cancelled: a
        handle is not resumable while a call is pending, so the resumed state predates the call.
        """
        out: list[LiveEvent] = []
        current = self._current
        if current is not None and current.number is not None and not current.done_sent and not current.discard:
            out.append(ResponseDone(current.number, current.samples, recv_t_us=recv_t_us))
        calls = tuple(sorted(self._pending_calls)) + undelivered_calls
        if calls:
            out.append(ToolCancel(calls, recv_t_us=recv_t_us))
        if not self._idle_reported or self.generating():
            out.append(Idle(recv_t_us=recv_t_us))
        self._saved_audio = OrderedDict((n, turn) for n, turn in self._audio.items() if turn.saved)
        self._reset_connection("")
        return out

    def expire_wait(self, now_us: int) -> list[LiveEvent]:
        """Idle once the wait for an expected reply has run out with nothing running (the model answered nothing).

        A turn that has made only tool calls and said nothing since is taken as ended then.
        """
        if self._waiting_since is None or self._waiting(now_us):
            return []
        current = self._current
        if current is not None and not current.ended:
            if not current.tool_only:
                return []
            self.call_turns_expired += 1
            self._waiting_since = None
            return self._end_turn(current, now_us)
        self._waiting_since = None
        return self._report_idle(now_us)

    # -- decoding --

    def decode(self, message: dict[str, Any], recv_t_us: int) -> list[LiveEvent]:
        out: list[LiveEvent] = []
        for key, value in message.items():
            handler = _HANDLERS.get(key)
            if handler is None:
                self.unknown_fields[key] += 1
                continue
            out.extend(handler(self, value or {}, recv_t_us))
        return out + self.take_cut_transcripts(recv_t_us)

    def _setup_complete(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        if self._ready_sent:
            return []
        self._ready_sent = True
        return [Ready(self.session_id, recv_t_us=t)]

    def _voice_activity(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        self.voice_activity_seen += 1
        # The API reference names the field "type"; the SDK's camelCase dump may name it
        # "voiceActivityType" (not confirmed). Both are read; anything else is counted below.
        kind = body.get("type", body.get("voiceActivityType"))
        if kind == "ACTIVITY_START":
            out = self._finish_user_text(t)
            self.speaking = True
            # New user input: whatever comes next answers it.
            self._discard_next = self._mute_user = False
            return [*out, SpeechStarted(recv_t_us=t)]
        if kind == "ACTIVITY_END":
            self.speaking = False
            self.last_speech_stopped_us = self._waiting_since = t
            self._idle_reported = False  # a reply is expected; Idle follows it, or the end of the wait
            return [SpeechStopped(recv_t_us=t)]
        self.ignored_fields[f"voiceActivity.{kind}"] += 1
        return []

    def _server_content(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        out: list[LiveEvent] = []
        for key in body:
            if key in IGNORED_CONTENT:
                self.ignored_fields[key] += 1
            elif key not in _CONTENT_KEYS:
                self.unknown_fields[f"serverContent.{key}"] += 1
        if "inputTranscription" in body:
            out.extend(self._input_transcript(body["inputTranscription"] or {}, t))
        if "modelTurn" in body:
            out.extend(self._model_turn(body["modelTurn"] or {}, t))
        if "outputTranscription" in body:
            out.extend(self._output_transcript(body["outputTranscription"] or {}, t))
        if body.get("interrupted"):
            out.extend(self._interrupted(t))
        if body.get("generationComplete"):
            out.extend(self._generation_complete(t))
        if body.get("turnComplete"):
            out.extend(self._turn_complete(t))
        return out

    def _input_transcript(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        text = body.get("text") or ""
        if self._mute_user or not text:
            return []
        self._user_text += text
        return [Transcript("user", self._user_text, False, recv_t_us=t)]

    def _finish_user_text(self, t: int) -> list[LiveEvent]:
        text, self._user_text = self._user_text.strip(), ""
        return [Transcript("user", text, True, recv_t_us=t)] if text else []

    def _turn(self, t: int) -> tuple[_Turn, list[LiveEvent]]:
        """The running turn; the first model output after the last turn starts a new one."""
        out: list[LiveEvent] = []
        current = self._current
        if current is not None and not current.ended and current.generation_complete:
            # Output after generationComplete without a turnComplete between (A3 broken): a new turn.
            out.extend(self._end_turn(current, t))
            current = None
        if current is not None and not current.ended and current.tool_only:
            # The reply that opened with a tool call goes on: it is no longer bounded by the reply wait.
            current.tool_only = False
            self._waiting_since = None
        if current is None or current.ended:
            current = self._current = _Turn(answers_results=self._results_for_reply)
            self.handle_stale = True  # a resumed session would not hold this turn
            self._results_for_reply = False
            self._waiting_since = None
            self._idle_reported = False
            self._swallow_turn_complete = False
            if self._discard_next:
                # The abandoned utterance stays muted until new speech: its transcript may trail.
                self._discard_next = False
                current.discard = True
                self._outgoing.append(
                    client_turns([DISCARDED_NOTE + (UNHEARD_TOOLS if current.answers_results else "")], turn_complete=False)
                )
        return current, out

    def _model_turn(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        out: list[LiveEvent] = []
        chunks: list[bytes] = []
        for part in body.get("parts") or []:
            blob = part.get("inlineData")
            if not isinstance(blob, dict):
                self.ignored_fields["modelTurn.part"] += 1  # text or thought parts: the audio is the reply
                continue
            mime = str(blob.get("mimeType", ""))
            if not mime.startswith("audio/pcm"):
                self.ignored_fields[f"modelTurn.{mime or 'no-mime'}"] += 1
                continue
            rate = re.search(r"rate=(\d+)", mime)
            if rate is not None and int(rate.group(1)) != OUT_RATE:
                out.append(Error("unexpected_audio_format", False, f"model audio is {mime}, expected {OUT_RATE} Hz; dropped", recv_t_us=t))
                continue
            data = blob.get("data", b"")
            pcm = data if isinstance(data, bytes) else base64.b64decode(data)
            if pcm:
                chunks.append(pcm)
        if not chunks:
            return out  # only audio starts or continues a turn
        turn, started = self._turn(t)
        out.extend(started)
        if turn.discard:
            return out
        for pcm in chunks:
            first = turn.number is None
            if first:
                self._last_number += 1
                turn.number = self._last_number
                self._audio[turn.number] = turn
                while len(self._audio) > AUDIO_RESPONSES_KEPT:
                    self._audio.popitem(last=False)
            turn.samples += len(pcm) // 2
            out.append(AudioOut(pcm, turn.number, recv_t_us=t))
            if first and turn.text:
                # Transcript text that came before the first audio was held until the number existed.
                out.append(Transcript("model", turn.text, False, turn.number, recv_t_us=t))
        return out

    def _output_transcript(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        text = body.get("text") or ""
        if not text:
            return []
        last = self._last_turn
        if (self._current is None or self._current.ended) and not self._waiting(t) and last is not None:
            # No reply is expected, so this is the tail of the turn that just ended: its transcript
            # lagged behind its turnComplete. It is shown as a further final piece of that turn.
            self.late_transcripts += 1
            if last.discard or last.cut:
                return []
            last.text += text
            return [Transcript("model", text.strip(), True, last.number, recv_t_us=t)] if text.strip() else []
        turn, out = self._turn(t)
        if turn.discard:
            return out
        turn.text += text
        if turn.number is not None and not turn.cut:
            out.append(Transcript("model", turn.text, False, turn.number, recv_t_us=t))
        return out

    def _interrupted(self, t: int) -> list[LiveEvent]:
        current = self._current
        if current is None or current.ended:
            return []
        out: list[LiveEvent] = []
        if current.number is not None and not current.generation_complete and not current.discard:
            out.append(Interrupted(current.number, recv_t_us=t))
            current.done_sent = True  # the session cuts it; no ResponseDone follows an Interrupted
        self._swallow_turn_complete = True
        return out + self._end_turn(current, t)

    def _generation_complete(self, t: int) -> list[LiveEvent]:
        current = self._current
        if current is None or current.ended:
            return []
        current.generation_complete = True
        if current.number is not None and not current.done_sent and not current.discard:
            current.done_sent = True
            return [ResponseDone(current.number, current.samples, recv_t_us=t)]
        return []

    def _turn_complete(self, t: int) -> list[LiveEvent]:
        current = self._current
        if current is None or current.ended:
            if self._swallow_turn_complete:
                self._swallow_turn_complete = False
                return []
            # A turn with no output: the model chose not to answer (proactive audio). Whatever was
            # expected is over, and a pending discard has nothing left to apply to.
            self._waiting_since = None
            self._discard_next = False
            out = [] if self.speaking else self._finish_user_text(t)
            return out + self._report_idle(t)
        out: list[LiveEvent] = []
        if current.number is not None and not current.done_sent and not current.discard:
            current.done_sent = True
            out.append(ResponseDone(current.number, current.samples, recv_t_us=t))
        if not current.discard and not current.cut and current.text:
            out.append(Transcript("model", current.text, True, current.number, recv_t_us=t))
        return out + self._end_turn(current, t)

    def _end_turn(self, turn: _Turn, t: int) -> list[LiveEvent]:
        turn.ended = True
        if turn.tool_only and self._waiting_since == turn.call_wait_us:
            self._waiting_since = None  # the wait its call started, unless a newer request replaced it
        if not turn.tool_only:
            self._last_turn = turn  # a turn of calls alone has no transcript for late text to join
        if self._current is turn:
            self._current = None
        out = [] if self.speaking else self._finish_user_text(t)
        if self._held_notes:
            notes, self._held_notes = self._held_notes, []
            self._outgoing.append(client_turns(notes, turn_complete=False))
        return out + self._report_idle(t)

    def _report_idle(self, t: int) -> list[LiveEvent]:
        if self._idle_reported or not self.idle(t):
            return []
        self._idle_reported = True
        return [Idle(recv_t_us=t)]

    def _tool_call(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        """Forward the calls of the running turn, or of the turn this message starts.

        A turn the session discarded, or the turn a pending discard applies to, forwards nothing:
        its calls are closed at once with a SILENT result, or they would stay open. A turn that a
        call starts is generating (client content waits for it) until other output, its end, or the
        end of the reply wait.
        """
        out: list[LiveEvent] = []
        current = self._current
        if current is None or current.ended:
            current, started = self._turn(t)
            out.extend(started)
            current.tool_only = True
            current.call_wait_us = self._waiting_since = t
        self.handle_stale = True  # a handle is not resumable while a call is pending
        discarded = current.discard
        closing: list[tuple[str, str, dict[str, Any]]] = []
        for call in body.get("functionCalls") or []:
            call_id, name, args = call.get("id"), call.get("name"), call.get("args", {})
            if not isinstance(call_id, str) or not isinstance(name, str):
                out.append(Error("bad_tool_call", False, f"tool call without id or name: {sorted(call)}", recv_t_us=t))
                continue
            if discarded:
                # Nobody asked for this reply. The call is closed at once, or it would stay open.
                closing.append((call_id, name, DISCARDED_CALL_RESULT))
                continue
            if not isinstance(args, dict):
                out.append(Error("bad_tool_arguments", False, f"tool {name} call {call_id}: arguments are not a JSON object", recv_t_us=t))
                continue
            self._pending_calls[call_id] = name
            out.append(ToolCall(call_id, name, args, recv_t_us=t))
        if closing:
            self._outgoing.append(tool_responses(closing, "silent"))
        return out

    def _tool_call_cancellation(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        ids = tuple(i for i in body.get("ids") or [] if isinstance(i, str))
        for call_id in ids:
            self._pending_calls.pop(call_id, None)
        return [ToolCancel(ids, recv_t_us=t)] if ids else []

    def _resumption_update(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        handle = body.get("newHandle")
        if not body.get("resumable") or not isinstance(handle, str) or not handle:
            # "resumable: True if the current session can be resumed at this point" (API reference):
            # the state has moved past the stored handle, which still resumes the older state.
            self.handle_stale = True
            return []
        self.resume_handle = handle
        self.handle_stale = False
        for turn in self._audio.values():
            if turn.ended:
                turn.saved = True
        return [ResumeToken(handle, recv_t_us=t)]

    def _go_away(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        try:
            self.go_away_s = parse_duration_s(body.get("timeLeft"))
        except ValueError as exc:
            self.go_away_s = 0.0
            return [Error("bad_go_away", False, f"goAway timeLeft unreadable ({exc}); reconnecting now", recv_t_us=t)]
        return []

    def _usage(self, body: dict[str, Any], t: int) -> list[LiveEvent]:
        counts: dict[str, int] = {}
        for key, suffix in (
            ("promptTokensDetails", "in"),
            ("responseTokensDetails", "out"),
            ("cacheTokensDetails", "cached"),
            ("toolUsePromptTokensDetails", "tool_in"),
        ):
            for entry in body.get(key) or []:
                tokens = entry.get("tokenCount")
                if isinstance(tokens, int):
                    name = f"{str(entry.get('modality', 'unspecified')).lower()}_{suffix}"
                    counts[name] = counts.get(name, 0) + tokens
        thoughts = body.get("thoughtsTokenCount")
        if isinstance(thoughts, int):
            counts["thoughts_out"] = thoughts
        prompt = body.get("promptTokenCount")
        return [Usage(counts, prompt if isinstance(prompt, int) else 0, recv_t_us=t)]


_CONTENT_KEYS = frozenset(
    {"inputTranscription", "modelTurn", "outputTranscription", "interrupted", "generationComplete", "turnComplete"}
) | IGNORED_CONTENT

_HANDLERS = {
    "setupComplete": Decoder._setup_complete,
    "voiceActivity": Decoder._voice_activity,
    "serverContent": Decoder._server_content,
    "toolCall": Decoder._tool_call,
    "toolCallCancellation": Decoder._tool_call_cancellation,
    "sessionResumptionUpdate": Decoder._resumption_update,
    "goAway": Decoder._go_away,
    "usageMetadata": Decoder._usage,
}
