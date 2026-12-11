"""Helpers for offline tests against the Bright Sky API.

Requests are served by an ``httpx.MockTransport`` from recorded Bright Sky
responses in ``tests/test_data/brightsky``, so the real ``httpx.AsyncClient``
and the client's error handling run unchanged without touching the network.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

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
