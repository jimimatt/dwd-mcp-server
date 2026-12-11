"""Helpers for offline tests against the Bright Sky API.

Requests are served by an ``httpx.MockTransport`` from recorded Bright Sky
responses in ``tests/test_data/brightsky``, so the real ``httpx.AsyncClient``
and the client's error handling run unchanged without touching the network.
"""

import json
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from dwd_mcp_server.brightsky_client import BrightSkyClient

TEST_DATA_DIR = Path(__file__).parent / "test_data" / "brightsky"

# Bright Sky endpoint -> recorded response (Aachen, 2026-12-10)
ENDPOINT_TEST_DATA = {
    "/current_weather": "current_weather_aachen.json",
    "/weather": "weather_aachen.json",
    "/alerts": "alerts_aachen.json",
    "/sources": "sources_aachen.json",
}

type Handler = Callable[[httpx.Request], httpx.Response]


def load_test_data(name: str) -> dict[str, Any]:
    """Load a recorded Bright Sky JSON response."""
    with (TEST_DATA_DIR / name).open(encoding="utf-8") as f:
        return json.load(f)


class RecordingTransport(httpx.MockTransport):
    """MockTransport that remembers every request it served."""

    def __init__(self, handler: Handler) -> None:
        self.requests: list[httpx.Request] = []

        def recording_handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        super().__init__(recording_handler)


def recorded_response_handler(request: httpx.Request) -> httpx.Response:
    """Serve the recorded response matching the request's endpoint."""
    name = ENDPOINT_TEST_DATA.get(request.url.path)
    if name is None:
        return httpx.Response(404, json={"title": "Not Found"})
    return httpx.Response(200, json=load_test_data(name))


type ClientFactory = Callable[[Handler], tuple[BrightSkyClient, RecordingTransport]]


class _FakeBrightSkyHandler(BaseHTTPRequestHandler):
    """Answers Bright Sky GET requests with the recorded responses."""

    def do_GET(self) -> None:  # noqa: N802 - name required by BaseHTTPRequestHandler
        name = ENDPOINT_TEST_DATA.get(urlsplit(self.path).path)
        status, body = (200, (TEST_DATA_DIR / name).read_bytes()) if name else (404, b'{"title": "Not Found"}')
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ANN401 - stdlib signature
        """Keep test output quiet."""


@contextmanager
def fake_brightsky_server() -> Generator[str]:
    """Run a local HTTP server serving the recorded responses; yields its base URL.

    For tests where the MockTransport can't reach, such as a server running in a subprocess.
    """
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeBrightSkyHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = httpd.server_address[:2]
        yield f"http://{host}:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
