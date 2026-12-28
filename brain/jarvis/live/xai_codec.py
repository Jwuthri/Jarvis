"""xAI (Grok Voice) realtime wire codec: the session.update encoder and a decoder built on the OpenAI one.

Pure code: no I/O and no provider SDK. xAI documents its realtime voice API as compatible with the
OpenAI Realtime API, and its event names and shapes match the GA names that ``openai_codec`` decodes,
so ``XaiDecoder`` subclasses ``openai_codec.Decoder`` and handles only the differences listed below.
Client events other than session.update are the OpenAI ones (``openai_codec.audio_append``,
``user_text``, ``notify_text``, ``assistant_text``, ``tool_result``, ``item_delete``,
``response_create``, ``response_cancel``, ``audio_clear``, ``silence``); every one of them is in the
xAI reference.

Documentation read on 2026-12-19 (docs.x.ai redirects to docs.grok.com; API host api.grok.com):

- https://docs.grok.com/developers/model-capabilities/audio/voice-agent (guide: session parameters,
  function calls, resumption, OpenAI compatibility section)
- https://docs.grok.com/voice-realtime.ws.json (machine-readable reference: every client and server
  event, with schemas and examples)
- https://docs.grok.com/developers/model-capabilities/audio/speech-to-speech
- https://docs.grok.com/developers/model-capabilities/audio/ephemeral-tokens
- https://docs.grok.com/developers/models/voice-agent-api (limits and billing)

Documented, and used here:

- Endpoint ``wss://api.grok.com/v1/realtime?model=<id>``. Models: ``grok-voice-latest`` (alias of
  ``grok-voice-3.0``), ``grok-voice-3.0`` (the newest, recommended for pinning), ``grok-voice-2.0``
  (deprecated).
- session.update: ``instructions``, ``voice`` (lowercase id, for example ``eve`` or ``ara``),
  ``reasoning.effort`` (``high``, the default, or ``none``), ``turn_detection`` at the top level of the
  session (``{"type": "server_vad"}`` or null; no silence, threshold or padding options),
  ``audio.input/output.format`` (``audio/pcm`` at 24000 Hz is the default), and
  ``audio.input.transcription.language_hint`` (BCP-47; bare ``es`` and ``pt`` are not accepted,
  unrecognised codes are ignored) and ``keyterms`` (at most 100, each at most 50 characters).
- Conversation items: messages with role user, assistant or system; ``input_text`` and
  ``output_text`` content; ``previous_item_id`` places an item; ``function_call_output`` takes an
  optional client-chosen ``id``. There is no image content type, so this provider has no vision.
- conversation.item.delete and conversation.item.deleted, response.cancel, input_audio_buffer.clear.
- Server events as decoded by ``openai_codec.Decoder``, with these differences:
  ``response.audio.delta`` is an alias of ``response.output_audio.delta``;
  ``conversation.item.input_audio_transcription.updated`` replaces ``...delta`` and carries the whole
  transcript so far, which may correct earlier text; ``conversation.created`` carries the conversation
  id; ``...transcription.failed``, ``conversation.item.done`` and ``rate_limits.updated`` are never sent.
- response.done documents ``id``, ``status`` (completed, cancelled or incomplete) and ``metadata``;
  it documents no ``usage``, so this adapter emits no ``Usage`` event. Billing is per minute of
  session with server_vad.
- Maximum session duration 120 minutes.

Assumptions (not in the documentation, or the documentation contradicts itself):

- Tools use the flat OpenAI shape ``{"type": "function", "name", "description", "parameters"}``,
  as in the guide's example. The reference schema nests them under ``function``. A wrong shape makes
  the server answer session.update with an error, which fails the connect loudly.
- ``audio.input.transcription.model`` = ``grok-transcribe`` is accepted: only the compatibility
  section names it (as the setting that enables ``...transcription.updated``); the parameter table
  does not. A rejected field fails the connect loudly; pass ``transcription_model=None`` to omit it.
- The language hint is the BCP-47 language subtag (``en-US`` becomes ``en``, as in the reference's
  example ``"en"``), except for Spanish and Portuguese, which keep the region the docs require.
- ``response.cancel`` with no running response gives the error of the reference's example (type and
  code ``invalid_request_error``, message "Cancellation failed: no active response found"). It is
  recognised by that message, as no specific code is documented.
- An error for ``response.create`` while a response runs (OpenAI's
  ``conversation_already_has_active_response``) is not documented; such an error is forwarded as a
  non-fatal Error and the response is not asked for again.
- A session that reaches 120 minutes ends by closing the socket (the adapter then reconnects); no
  expiry event is documented. OpenAI's ``session_expired`` code is still honoured if it comes.
- previous_item_id ``"root"`` places an item first, as in OpenAI's API (used only when a cut response
  was the first item of the conversation).
- The server VAD's end-of-turn silence is at most 1000 ms (undocumented); a discard during the user's
  speech appends twice that as silence (see ``openai_codec.Decoder.discard_unheard``).
- input_audio_buffer.clear is accepted with server_vad. The guide calls commit and clear "needed
  only" for manual turns; the reference does not restrict clear.
- Deleting an assistant item and creating an ``output_text`` assistant item in its place leaves only
  the new words in the model's context, as measured on OpenAI. ``conversation.item.truncate`` is not
  used: on OpenAI it left the unheard words in context, and xAI's behaviour is not measured.
- The heard-word estimate of a cut response uses the speaking pace measured on OpenAI voices.
"""

from __future__ import annotations

import re
import secrets
from typing import Any
from urllib.parse import urlencode

from jarvis.live import openai_codec as oc
from jarvis.live.base import LiveEvent, SessionConfig, Transcript

ENDPOINT = "wss://api.grok.com/v1/realtime"
DEFAULT_MODEL = "grok-voice-3.0"  # newest on 2026-12-19; grok-voice-latest is an alias that can move
DEFAULT_VOICE = "eve"
DEFAULT_TRANSCRIPTION_MODEL = "grok-transcribe"
REASONING_EFFORTS = ("high", "none")
DEFAULT_REASONING_EFFORT = "high"  # the provider's default

# The OpenAI decoder's heard-word estimate and silence bursts are computed at this rate, and the
# session.update below asks xAI for it in both directions.
RATE = oc.RATE

MAX_KEYTERMS = 100
MAX_KEYTERM_CHARS = 50
_REGION_REQUIRED = frozenset({"es", "pt"})

# Assumed, not documented: see the module docstring. Used only for the silence that ends an
# abandoned turn at a discard; xAI's turn detection takes no options.
ASSUMED_VAD_SILENCE_MS = 1000
DISCARD_TURN_DETECTION = oc.TurnDetection(type="server_vad", silence_duration_ms=ASSUMED_VAD_SILENCE_MS)

# Recognised by message, see the module docstring; counted in ignored_errors, not forwarded.
CANCEL_NOT_ACTIVE = "cancel_not_active"
_CANCEL_NOT_ACTIVE_PREFIX = "cancellation failed"

# Documented server events that carry nothing the adapter forwards, on top of openai_codec.SILENT_TYPES.
SILENT_TYPES = frozenset({"conversation.created"})

_OUTPUT_ID_PREFIX = "fco_"

# xAI API keys start with "xai-"; the shape of a client secret is not documented, so anything with
# that prefix, and OpenAI-shaped secrets and JWTs (openai_codec.redact), are hidden.
_XAI_SECRET_PATTERN = re.compile(r"\bxai-[A-Za-z0-9_\-.]+")


def redact(text: str) -> str:
    """Replace anything shaped like an xAI key, a client secret or a JWT with a placeholder."""
    return oc.redact(_XAI_SECRET_PATTERN.sub("<redacted>", text))


def connect_url(model: str) -> str:
    if not model:
        raise ValueError("model must not be empty")
    return f"{ENDPOINT}?{urlencode({'model': model})}"


def language_hint(tag: str) -> str:
    """``audio.input.transcription.language_hint`` from a BCP-47 tag ("en-US" -> "en", "es-MX" kept)."""
    parts = tag.strip().split("-")
    code = parts[0].lower()
    if not (2 <= len(code) <= 3 and code.isalpha()):
        raise ValueError(f"language must be a BCP-47 tag, got {tag!r}")
    if code in _REGION_REQUIRED:
        if len(parts) < 2 or not parts[1]:
            raise ValueError(f"xAI needs a regional tag for {code!r} (for example {code}-MX or {code}-BR), got {tag!r}")
        return f"{code}-{parts[1].upper()}"
    return code


def _keyterms(vocabulary: list[str]) -> list[str]:
    if len(vocabulary) > MAX_KEYTERMS:
        raise ValueError(f"xAI takes at most {MAX_KEYTERMS} key terms, got {len(vocabulary)}")
    long = [term for term in vocabulary if len(term) > MAX_KEYTERM_CHARS]
    if long:
        raise ValueError(f"xAI key terms must be at most {MAX_KEYTERM_CHARS} characters: {long}")
    return list(vocabulary)


def _function_tool(tool: dict[str, Any]) -> dict[str, Any]:
    missing = [k for k in ("name", "description", "parameters") if k not in tool]
    if missing:
        raise ValueError(f"tool declaration {tool.get('name', '?')!r} lacks {', '.join(missing)}")
    return {"type": "function", "name": tool["name"], "description": tool["description"], "parameters": tool["parameters"]}


def session_update(
    cfg: SessionConfig,
    *,
    transcription_model: str | None = DEFAULT_TRANSCRIPTION_MODEL,
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
) -> dict[str, Any]:
    """session.update for xAI, filled from the SessionConfig. The model goes in the URL (``connect_url``)."""
    if not cfg.voice:
        raise ValueError("voice must not be empty")
    if reasoning_effort not in REASONING_EFFORTS:
        raise ValueError(f"reasoning_effort must be one of {REASONING_EFFORTS}, got {reasoning_effort!r}")
    if transcription_model == "":
        raise ValueError("transcription_model must be a model id or None")
    transcription: dict[str, Any] = {}
    if transcription_model is not None:
        transcription["model"] = transcription_model
    transcription["language_hint"] = language_hint(cfg.language)
    if cfg.vocabulary:
        transcription["keyterms"] = _keyterms(cfg.vocabulary)
    pcm = {"type": "audio/pcm", "rate": RATE}
    return {
        "type": "session.update",
        "session": {
            "instructions": cfg.instructions,
            "voice": cfg.voice,
            "reasoning": {"effort": reasoning_effort},
            "turn_detection": {"type": "server_vad"},
            "audio": {
                "input": {"format": pcm, "transcription": transcription},
                "output": {"format": dict(pcm)},
            },
            "tools": [_function_tool(t) for t in cfg.tools],
        },
    }


def with_output_id(event: dict[str, Any]) -> dict[str, Any]:
    """The event, with a client-chosen id added if it creates a function_call_output item without one.

    The decoder needs the output item's id to delete an unheard result. OpenAI's server echoes it in
    conversation.item.added; xAI documents that echo only for user and assistant messages, but
    documents the optional client-chosen id, so the id is set here instead.
    """
    item = event.get("item")
    if event.get("type") != "conversation.item.create" or not isinstance(item, dict):
        return event
    if item.get("type") != "function_call_output" or "id" in item:
        return event
    return {**event, "item": {**item, "id": _OUTPUT_ID_PREFIX + secrets.token_hex(8)}}


def _is_cancel_not_active(event: dict[str, Any]) -> bool:
    err = event.get("error") or {}
    return str(err.get("message", "")).strip().lower().startswith(_CANCEL_NOT_ACTIVE_PREFIX)


class XaiDecoder(oc.Decoder):
    """``openai_codec.Decoder`` for xAI's realtime events; see the module docstring for the differences.

    ``note_sent`` must see function_call_output items that carry their id (``with_output_id``).

    No response.create goes out while a tool call has no result. xAI's guide (voice-agent page,
    function calling, read 2026-12-19): "Do not send response.create until all function call outputs
    have been submitted", because a response created earlier is generated "without the complete
    context from all tool results". A response the adapter asks for meanwhile (a notify text, typed
    user text, an "interrupt" tool result, or the request that follows a cancelled response) is
    held: ``held_response`` is set, the decoder stays idle, and the request is made again once the
    last open call is answered (``request_response`` with no open call sends it). A discard drops the
    held request, as it drops a request that follows a running response; a new connection drops it
    with everything else.
    """

    def __init__(self) -> None:
        super().__init__(DISCARD_TURN_DETECTION)

    def _reset_connection(self) -> None:
        super()._reset_connection()
        self.held_response = False  # a response was asked for while tool calls were open

    def request_response(self, *, acknowledge: bool = False, answer_only: bool = False) -> None:
        # Keep xAI's plain response.create even for a verified click. The per-response
        # tool choice and readback instructions are specific to the OpenAI adapter.
        if self._pending_calls:
            self._hold_response()
            return
        self.held_response = False  # the response.create sent now serves the held request too
        super().request_response()

    def _hold_response(self) -> None:
        self.held_response = True
        self.retry_response = False  # the held request is made again in its place

    def discard_unheard(self) -> list[dict[str, Any]]:
        self.held_response = False
        return super().discard_unheard()

    def _response_done_hold(self, event: dict[str, Any]) -> None:
        """Hold the response.create a running response's done would release while calls are open."""
        resp = self._responses.get(str((event.get("response") or {}).get("id")))
        if resp is not None and resp.request_on_done and self._pending_calls and resp.response_id not in self._ended:
            resp.request_on_done = False
            self._requested = False
            self._hold_response()

    def note_sent(self, event: dict[str, Any]) -> None:
        super().note_sent(event)
        item = event.get("item") if event.get("type") == "conversation.item.create" else None
        if not isinstance(item, dict) or item.get("type") != "function_call_output":
            return
        item_id = item.get("id")
        if not isinstance(item_id, str):
            raise ValueError("an xAI function_call_output must carry a client-chosen id (see with_output_id)")
        result = self._tool_results.get(str(item.get("call_id")))
        if result is not None and result.output_item is None:
            result.output_item = item_id

    def decode(self, event: dict[str, Any], recv_t_us: int) -> list[LiveEvent]:
        kind = event.get("type")
        if kind == "response.audio.delta":
            event = {**event, "type": "response.output_audio.delta"}
        elif kind == "conversation.item.input_audio_transcription.updated":
            return self._user_transcript_updated(event, recv_t_us)
        elif kind == "response.output_audio_transcript.done" and "transcript" not in event:
            # The reference's example omits the field its schema lists; the deltas hold the text.
            event = {**event, "transcript": self._transcript_so_far(event)}
        elif kind == "conversation.item.added" and (event.get("item") or {}).get("id") in self._deleted:
            # The echo of an item created with a client id that was deleted before the echo came.
            return []
        elif kind == "error":
            if _is_cancel_not_active(event):
                # interrupt() raced the server's own cancel at barge-in. Not a failed response.create.
                self.ignored_errors[CANCEL_NOT_ACTIVE] += 1
                return []
            err = event.get("error") or {}
            # The base decoder redacts only OpenAI-shaped secrets.
            event = {**event, "error": {**err, "message": redact(str(err.get("message", "")))}}
        elif kind in SILENT_TYPES:
            return []
        elif kind == "response.done":
            self._response_done_hold(event)
        return super().decode(event, recv_t_us)

    def _user_transcript_updated(self, ev: dict[str, Any], t: int) -> list[LiveEvent]:
        item_id = ev["item_id"]
        if item_id in self._muted_user_items or item_id in self._finished_user_items:
            return []
        text = ev["transcript"]
        self._user_text[item_id] = text
        return [Transcript("user", text, False, item_id=item_id, recv_t_us=t)]

    def _transcript_so_far(self, ev: dict[str, Any]) -> str:
        resp = self._responses.get(str(ev.get("response_id")))
        return resp.transcripts.get(str(ev.get("item_id")), "") if resp is not None else ""
