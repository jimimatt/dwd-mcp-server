"""Shared pytest fixtures for offline Bright Sky tests (helpers live in ``helpers.py``)."""

import pytest

from dwd_mcp_server import server
from dwd_mcp_server.brightsky_client import BrightSkyClient

from .helpers import ClientFactory, Handler, RecordingTransport, recorded_response_handler


@pytest.fixture
def make_client() -> ClientFactory:
    """Build a BrightSkyClient whose requests go to the given handler."""

    def _make(handler: Handler) -> tuple[BrightSkyClient, RecordingTransport]:
        transport = RecordingTransport(handler)
        return BrightSkyClient(transport=transport), transport

    return _make


@pytest.fixture
def brightsky_transport() -> RecordingTransport:
    """Transport serving the recorded Bright Sky responses."""
    return RecordingTransport(recorded_response_handler)


@pytest.fixture
def offline_server(monkeypatch: pytest.MonkeyPatch, brightsky_transport: RecordingTransport) -> RecordingTransport:
    """Point the MCP server's module-level client at the recorded-data transport."""
    monkeypatch.setattr(server, "client", BrightSkyClient(transport=brightsky_transport))
    return brightsky_transport
