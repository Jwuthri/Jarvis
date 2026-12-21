"""A stand-in for the model servers on this Mac: an OpenAI-compatible chat server (Ollama, LM Studio or
another kind) and a whisper-like transcription server, on 127.0.0.1 in a thread.

Every request is recorded with its method, path, lower-case headers, and its JSON body or multipart
fields and files. Chat answers, errors, transcription texts and delays are queued by the test.
"""

from __future__ import annotations

import email.parser
import email.policy
import json
import select
import socket
import threading
import time
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal

ServerKind = Literal["ollama", "lmstudio", "other"]
REMOTE_HOST = "https://ollama.com:443"


def chat_answer(
    text: str = "",
    calls: Sequence[tuple[str, str, dict[str, Any]]] = (),
    *,
    finish: str = "stop",
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
) -> dict[str, Any]:
    """A Chat Completions answer: ``calls`` are (id, name, arguments)."""
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if calls:
        message["tool_calls"] = [
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for call_id, name, args in calls
        ]
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": prompt_tokens + completion_tokens},
    }


def _multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, str, bytes]]]:
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body
    )
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, str, bytes]] = {}
    for part in message.iter_parts():  # type: ignore[attr-defined]
        name = part.get_param("name", header="content-disposition")
        data = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename is None:
            fields[name] = data.decode("utf-8")
        else:
            files[name] = (filename, part.get_content_type(), data)
    return fields, files


class FakeLocalServer:
    """An OpenAI-compatible chat server and a whisper-like transcription server on 127.0.0.1:0, in a thread
    (stdlib http.server). Records every request (path, headers, JSON or multipart fields).

    ``kind`` decides the extra routes: Ollama answers /api/tags and /api/version, LM Studio /api/v0/models,
    another kind neither. ``remote`` models are listed by Ollama with ``remote_host`` and ``remote_model``.
    A chat call with nothing queued answers 500, so a test never gets an answer it did not ask for.
    ``disconnects`` counts the delayed requests whose client went away before the answer.
    """

    def __init__(
        self,
        *,
        kind: ServerKind = "ollama",
        models: Sequence[str] = ("qwen3:4b-instruct-2507",),
        remote: Sequence[str] = (),
        version: str = "0.13.5",
    ) -> None:
        self.kind = kind
        self.version = version
        self.requests: list[dict[str, Any]] = []
        self.disconnects = 0
        self._models = list(models)
        self._remote = list(remote)
        self._answers: list[tuple[int, dict[str, Any]]] = []
        self._texts: list[str] = []
        self._delays: list[tuple[float, str | None]] = []
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""
        self.stt_url = ""

    # Test controls.

    def set_models(self, models: Sequence[str], remote: Sequence[str] = ()) -> None:
        """Change what /api/tags and /v1/models list."""
        with self._lock:
            self._models = list(models)
            self._remote = list(remote)

    def reply_with(self, *answers: dict[str, Any]) -> None:
        """Queue raw chat completion JSON answers."""
        with self._lock:
            self._answers.extend((200, answer) for answer in answers)

    def fail_with(self, status: int, error: str) -> None:
        """The next chat call answers ``status`` with {"error": error}."""
        with self._lock:
            self._answers.append((status, {"error": error}))

    def transcribe_as(self, *texts: str) -> None:
        """Queue transcription texts ("" when none is queued)."""
        with self._lock:
            self._texts.extend(texts)

    def delay(self, seconds: float, *, path: str | None = None) -> None:
        """The next answer (or the next answer on ``path``, such as "/v1/chat/completions") waits."""
        with self._lock:
            self._delays.append((seconds, path))

    def start(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        server.daemon_threads = True
        self._server = server
        port = server.server_address[1]
        self.url = f"http://127.0.0.1:{port}/v1"
        self.stt_url = f"http://127.0.0.1:{port}/v1/audio/transcriptions"
        self._thread = threading.Thread(target=server.serve_forever, args=(0.05,), name="fake-local-server", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    # The routes.

    def _take_delay(self, path: str) -> float:
        with self._lock:
            for index, (seconds, wanted) in enumerate(self._delays):
                if wanted is None or wanted == path:
                    del self._delays[index]
                    return seconds
        return 0.0

    def _wait(self, connection: socket.socket, seconds: float) -> bool:
        """Wait ``seconds``; False when the client went away first."""
        deadline = time.monotonic() + seconds
        while not self._stopping.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                return True
            readable, _, _ = select.select([connection], [], [], min(left, 0.05))
            if readable:
                try:
                    if connection.recv(1, socket.MSG_PEEK) == b"":
                        return False
                except OSError:
                    return False
        return False

    def _tags(self) -> dict[str, Any]:
        local = [{"name": name, "model": name, "size": 1} for name in self._models]
        remote = [
            {"name": name, "model": name, "remote_model": name.split(":")[0], "remote_host": REMOTE_HOST}
            for name in self._remote
        ]
        return {"models": local + remote}

    def _route(self, method: str, path: str) -> tuple[int, Any]:
        with self._lock:
            if method == "GET" and path == "/v1/models":
                return 200, {"object": "list", "data": [{"id": name, "object": "model"} for name in self._models + self._remote]}
            if method == "GET" and path == "/api/tags" and self.kind == "ollama":
                return 200, self._tags()
            if method == "GET" and path == "/api/version" and self.kind == "ollama":
                return 200, {"version": self.version}
            if method == "GET" and path == "/api/v0/models" and self.kind == "lmstudio":
                return 200, {"object": "list", "data": [{"id": name, "type": "llm"} for name in self._models]}
            if method == "POST" and path == "/v1/chat/completions":
                if not self._answers:
                    return 500, {"error": "the fake server has no answer queued"}
                return self._answers.pop(0)
            if method == "POST" and path == "/v1/audio/transcriptions":
                return 200, {"text": self._texts.pop(0) if self._texts else ""}
        return 404, {"error": "not found"}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                pass  # the test reads ``requests``, not stderr

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                record: dict[str, Any] = {
                    "method": method,
                    "path": self.path,
                    "headers": {name.lower(): value for name, value in self.headers.items()},
                    "json": None,
                    "fields": {},
                    "files": {},
                }
                content_type = self.headers.get("Content-Type") or ""
                if content_type.startswith("application/json"):
                    record["json"] = json.loads(body)
                elif content_type.startswith("multipart/form-data"):
                    record["fields"], record["files"] = _multipart(content_type, body)
                with fake._lock:
                    fake.requests.append(record)
                seconds = fake._take_delay(self.path)
                if seconds and not fake._wait(self.connection, seconds):
                    with fake._lock:
                        fake.disconnects += 1
                    self.close_connection = True
                    return
                status, answer = fake._route(method, self.path)
                data = json.dumps(answer).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    self.close_connection = True

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

        return Handler
