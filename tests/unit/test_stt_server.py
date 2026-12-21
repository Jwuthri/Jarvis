"""Speech to text through a transcription server on this Mac, against fake servers on 127.0.0.1."""

from __future__ import annotations

import io
import socket
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from jarvis.live.local_voice.base import SpeechError
from jarvis.live.local_voice.stt_server import ServerSpeech

from tests.unit.local_fakes import FakeLocalServer

PCM = bytes(range(256)) * 25  # 6400 bytes: 200 ms at 16 kHz


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class _FixedAnswer:
    """A server on 127.0.0.1 that gives every request the same status and body."""

    def __init__(self, status: int, body: bytes) -> None:
        answer = (status, body)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass  # the test reads the engine's error, not stderr

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(answer[0])
                self.send_header("Content-Length", str(len(answer[1])))
                self.end_headers()
                self.wfile.write(answer[1])

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1/audio/transcriptions"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class ServerSpeechTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.server = FakeLocalServer()
        self.server.start()
        self.addCleanup(self.server.stop)

    async def test_load_and_one_utterance(self) -> None:
        engine = ServerSpeech(self.server.stt_url, "")
        await engine.load()
        self.server.transcribe_as("what time is it")
        text = await engine.transcribe(PCM, language="en-US", vocabulary=["Jarvis", "Ollama"])
        self.assertEqual(text, "what time is it")
        record = self.server.requests[-1]
        self.assertEqual((record["method"], record["path"]), ("POST", "/v1/audio/transcriptions"))
        self.assertEqual(
            record["fields"],
            {"model": "whisper-1", "language": "en", "response_format": "json", "temperature": "0", "prompt": "Jarvis, Ollama"},
        )
        filename, content_type, data = record["files"]["file"]
        self.assertEqual((filename, content_type), ("audio.wav", "audio/wav"))
        with wave.open(io.BytesIO(data), "rb") as reader:
            self.assertEqual((reader.getnchannels(), reader.getsampwidth(), reader.getframerate()), (1, 2, 16000))
            self.assertEqual(reader.readframes(reader.getnframes()), PCM)
        self.assertNotIn("authorization", record["headers"])

    async def test_model_given_and_no_prompt_without_vocabulary(self) -> None:
        engine = ServerSpeech(self.server.stt_url, "large-v3-turbo")
        await engine.transcribe(PCM, language="DE-de", vocabulary=[])
        fields = self.server.requests[-1]["fields"]
        self.assertEqual(fields["model"], "large-v3-turbo")
        self.assertEqual(fields["language"], "de")
        self.assertNotIn("prompt", fields)

    async def test_prompt_is_cut_to_500_characters(self) -> None:
        engine = ServerSpeech(self.server.stt_url, "")
        await engine.transcribe(PCM, language="en", vocabulary=["x" * 300, "y" * 300])
        self.assertEqual(len(self.server.requests[-1]["fields"]["prompt"]), 500)

    async def test_empty_text(self) -> None:
        engine = ServerSpeech(self.server.stt_url, "")
        self.assertEqual(await engine.transcribe(PCM, language="en-US", vocabulary=[]), "")

    async def test_http_error(self) -> None:
        fixed = _FixedAnswer(500, b'{"error": "boom"}')
        self.addCleanup(fixed.stop)
        port = fixed.url.split(":")[2].split("/")[0]
        with self.assertRaises(SpeechError) as caught:
            await ServerSpeech(fixed.url, "").transcribe(PCM, language="en-US", vocabulary=[])
        self.assertEqual(caught.exception.reason, f"the speech-to-text server at 127.0.0.1:{port} answered HTTP 500")

    async def test_not_json(self) -> None:
        for body in (b"<html>hello</html>", b'["text"]', b'{"text": 5}'):
            fixed = _FixedAnswer(200, body)
            self.addCleanup(fixed.stop)
            port = fixed.url.split(":")[2].split("/")[0]
            with self.assertRaises(SpeechError) as caught:
                await ServerSpeech(fixed.url, "").transcribe(PCM, language="en-US", vocabulary=[])
            self.assertEqual(
                caught.exception.reason,
                f'the speech-to-text server at 127.0.0.1:{port} did not answer with JSON {{"text": ...}}: is it a whisper server?',
            )

    async def test_nothing_listening(self) -> None:
        port = _closed_port()
        engine = ServerSpeech(f"http://127.0.0.1:{port}/v1/audio/transcriptions", "")
        sentence = f"no speech-to-text server answers at 127.0.0.1:{port}: start whisper-server (see the README, Try it on your Mac)"
        with self.assertRaises(SpeechError) as caught:
            await engine.load()
        self.assertEqual(caught.exception.reason, sentence)
        with self.assertRaises(SpeechError) as caught:
            await engine.transcribe(PCM, language="en-US", vocabulary=[])
        self.assertEqual(caught.exception.reason, sentence)

    async def test_an_address_off_this_mac_is_refused(self) -> None:
        with self.assertRaises(SpeechError) as caught:
            await ServerSpeech("http://192.168.1.2:8178/v1/audio/transcriptions", "").load()
        self.assertIn("must be on this Mac", caught.exception.reason)


if __name__ == "__main__":
    unittest.main()
