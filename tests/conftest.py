"""Shared fixtures for offline tests against the Bright Sky API.

Requests are served by an ``httpx.MockTransport`` from recorded Bright Sky
responses in ``tests/fixtures/brightsky``, so the real ``httpx.AsyncClient``
and the client's error handling run unchanged without touching the network.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from dwd_mcp_server import server
from dwd_mcp_server.brightsky_client import BrightSkyClient

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "brightsky"

# Bright Sky endpoint -> recorded response (Aachen, 2026-12-10)
ENDPOINT_FIXTURES = {
    "/current_weather": "current_weather_aachen.json",
    "/weather": "weather_aachen.json",
    "/alerts": "alerts_aachen.json",
    "/sources": "sources_aachen.json",
}

type Handler = Callable[[httpx.Request], httpx.Response]


def load_fixture(name: str) -> dict[str, Any]:
    """Load a recorded Bright Sky JSON response."""
    with (FIXTURES_DIR / name).open(encoding="utf-8") as f:
        return json.load(f)


class RecordingTransport(httpx.MockTransport):
    """MockTransport that remembers every request it served."""

    def __init__(self, handler: Handler) -> None:
        self.requests: list[httpx.Request] = []

        def recording_handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        super().__init__(recording_handler)


def fixture_handler(request: httpx.Request) -> httpx.Response:
    """Serve the recorded response matching the request's endpoint."""
    name = ENDPOINT_FIXTURES.get(request.url.path)
    if name is None:
        return httpx.Response(404, json={"title": "Not Found"})
    return httpx.Response(200, json=load_fixture(name))


type ClientFactory = Callable[[Handler], tuple[BrightSkyClient, RecordingTransport]]


@pytest.fixture
def make_client() -> ClientFactory:
    """Build a BrightSkyClient whose requests go to the given handler."""

    def _make(handler: Handler) -> tuple[BrightSkyClient, RecordingTransport]:
        transport = RecordingTransport(handler)
        return BrightSkyClient(transport=transport), transport

    return _make


@pytest.fixture
def brightsky_transport() -> RecordingTransport:
    """Transport serving the recorded Bright Sky fixtures."""
    return RecordingTransport(fixture_handler)


@pytest.fixture
def offline_server(monkeypatch: pytest.MonkeyPatch, brightsky_transport: RecordingTransport) -> RecordingTransport:
    """Point the MCP server's module-level client at the fixture transport."""
    monkeypatch.setattr(server, "client", BrightSkyClient(transport=brightsky_transport))
    return brightsky_transport
