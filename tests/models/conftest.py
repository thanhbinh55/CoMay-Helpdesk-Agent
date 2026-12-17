"""A local HTTP server that speaks the OpenAI streaming protocol, so tests cover the real SDK."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gomay.models.base import ModelInfo
from gomay.models.openai_compat import OpenAICompatModel


class FakeLLMServer:
    """Plays `replies` in order: a list is an event stream, a tuple is (status, body, headers).

    A float inside a list pauses that many seconds, to imitate a hanging stream.
    """

    def __init__(self):
        self.replies, self.requests = [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                outer.requests.append(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                reply = outer.replies.pop(0)
                try:
                    if isinstance(reply, tuple):
                        self._plain(*reply)
                    else:
                        self._stream(reply)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Leaving early is the point of the abort tests.

            def _plain(self, status, body, headers=None):
                raw = (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(status)
                for name, value in {"Content-Length": str(len(raw)), **(headers or {})}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw)

            def _stream(self, chunks):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in chunks:
                    if isinstance(chunk, float):
                        time.sleep(chunk)
                        continue
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")

            def log_message(self, *args):
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._http.daemon_threads = True
        threading.Thread(target=self._http.serve_forever, args=(0.02,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self._http.server_port}/v1"

    def close(self):
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def llm():
    server = FakeLLMServer()
    yield server
    server.close()


@pytest.fixture
def client(llm, monkeypatch):
    """The real adapter pointed at the local server, without waiting between retries."""
    monkeypatch.setattr("gomay.models.openai_compat.jittered_backoff", lambda attempt: 0.0)

    def build(*replies, name="Qwen-27B", window=65_536, **options):
        llm.replies += replies
        info = ModelInfo(name, window, 4_000, input_price=0.40, output_price=1.00)
        return OpenAICompatModel(info, api_key="k", base_url=llm.url, **options)

    return build
