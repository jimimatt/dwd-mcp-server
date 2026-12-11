"""Offline tests for the Bright Sky client and MCP tools.

HTTP traffic is served from recorded responses (see ``helpers.py``); outputs
are compared against syrupy snapshots in ``__snapshots__``. Run
``uv run pytest --snapshot-update`` to accept an intended output change.
"""

import json
from datetime import date
from typing import TYPE_CHECKING

import httpx
import pytest

from dwd_mcp_server import server
from dwd_mcp_server.brightsky_client import (
    BrightSkyClient,
    BrightSkyError,
    format_alerts,
    format_current_weather,
    format_forecast,
    format_sources,
)

from .helpers import ClientFactory, RecordingTransport, load_test_data

if TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion

AACHEN = (50.7753, 6.0839)


class TestClientRequests:
    """The client sends the expected requests and returns the JSON body."""

    @pytest.mark.asyncio
    async def test_get_current_weather(self, brightsky_transport: RecordingTransport) -> None:
        client = BrightSkyClient(transport=brightsky_transport)

        result = await client.get_current_weather(*AACHEN)

        assert result == load_test_data("current_weather_aachen.json")
        (request,) = brightsky_transport.requests
        assert request.method == "GET"
        assert request.url.path == "/current_weather"
        assert dict(request.url.params) == {"lat": "50.7753", "lon": "6.0839", "tz": "Europe/Berlin"}

    @pytest.mark.asyncio
    async def test_get_weather_forecast_clamps_days(self, brightsky_transport: RecordingTransport) -> None:
        client = BrightSkyClient(transport=brightsky_transport)

        await client.get_weather_forecast(*AACHEN, days=42)

        (request,) = brightsky_transport.requests
        params = request.url.params
        assert request.url.path == "/weather"
        span = date.fromisoformat(params["last_date"]) - date.fromisoformat(params["date"])
        assert span.days == 10

    @pytest.mark.asyncio
    async def test_get_alerts_without_location(self, brightsky_transport: RecordingTransport) -> None:
        client = BrightSkyClient(transport=brightsky_transport)

        await client.get_alerts()

        (request,) = brightsky_transport.requests
        assert request.url.path == "/alerts"
        assert dict(request.url.params) == {"tz": "Europe/Berlin"}

    @pytest.mark.asyncio
    async def test_get_sources(self, brightsky_transport: RecordingTransport) -> None:
        client = BrightSkyClient(transport=brightsky_transport)

        await client.get_sources(*AACHEN, max_dist=10000)

        (request,) = brightsky_transport.requests
        assert request.url.path == "/sources"
        assert request.url.params["max_dist"] == "10000"


class TestClientErrors:
    """HTTP failures are turned into BrightSkyError by the real httpx code path."""

    @pytest.mark.asyncio
    async def test_404_means_no_data(self, make_client: ClientFactory) -> None:
        client, _ = make_client(lambda _request: httpx.Response(404, json={"title": "Not Found"}))

        with pytest.raises(BrightSkyError, match=r"^No weather data found for the given location\.$"):
            await client.get_current_weather(*AACHEN)

    @pytest.mark.asyncio
    async def test_other_status_includes_code_and_body(self, make_client: ClientFactory) -> None:
        client, _ = make_client(lambda _request: httpx.Response(500, text="upstream exploded"))

        with pytest.raises(BrightSkyError, match=r"^API request failed: 500 - upstream exploded$") as exc_info:
            await client.get_current_weather(*AACHEN)
        assert isinstance(exc_info.value.__cause__, httpx.HTTPStatusError)

    @pytest.mark.asyncio
    async def test_transport_error(self, make_client: ClientFactory) -> None:
        def fail(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client, _ = make_client(fail)

        with pytest.raises(BrightSkyError, match=r"^API request failed: connection refused$") as exc_info:
            await client.get_current_weather(*AACHEN)
        assert isinstance(exc_info.value.__cause__, httpx.ConnectError)


class TestFormatterSnapshots:
    """Formatters applied to recorded responses."""

    def test_format_current_weather(self, snapshot: SnapshotAssertion) -> None:
        assert format_current_weather(load_test_data("current_weather_aachen.json")) == snapshot

    def test_format_forecast(self, snapshot: SnapshotAssertion) -> None:
        assert format_forecast(load_test_data("weather_aachen.json")) == snapshot

    def test_format_alerts(self, snapshot: SnapshotAssertion) -> None:
        assert format_alerts(load_test_data("alerts_aachen.json")) == snapshot

    def test_format_alerts_without_location_has_no_regions(self) -> None:
        data = load_test_data("alerts_aachen.json")
        del data["location"]

        (alert,) = format_alerts(data)["alerts"]

        assert alert["regions"] == []

    def test_format_alerts_falls_back_to_english(self) -> None:
        data = load_test_data("alerts_aachen.json")
        for key in ("headline_de", "event_de", "description_de", "instruction_de"):
            del data["alerts"][0][key]

        (alert,) = format_alerts(data)["alerts"]

        assert alert["headline"] == "Official WARNING of WIND GUSTS"
        assert alert["event"] == "wind gusts"
        assert alert["description"].startswith("There is a risk of wind gusts")
        assert alert["instruction"].startswith("Hazard(s) to expect")

    def test_format_sources(self, snapshot: SnapshotAssertion) -> None:
        assert format_sources(load_test_data("sources_aachen.json")) == snapshot


@pytest.mark.usefixtures("offline_server")
class TestToolSnapshots:
    """MCP tools end to end, with the network replaced by recorded responses."""

    @pytest.mark.asyncio
    async def test_get_current_weather(self, snapshot: SnapshotAssertion) -> None:
        assert json.loads(await server.get_current_weather("Aachen")) == snapshot

    @pytest.mark.asyncio
    async def test_get_weather_forecast(self, snapshot: SnapshotAssertion) -> None:
        assert json.loads(await server.get_weather_forecast("50.7753, 6.0839", days=1)) == snapshot

    @pytest.mark.asyncio
    async def test_get_weather_alerts_for_location(self, snapshot: SnapshotAssertion) -> None:
        assert json.loads(await server.get_weather_alerts("Aachen")) == snapshot

    @pytest.mark.asyncio
    async def test_get_weather_alerts_nationwide(self, offline_server: RecordingTransport) -> None:
        data = json.loads(await server.get_weather_alerts(None))

        assert data["location_query"] == "Deutschland (alle Warnungen)"
        assert "coordinates" not in data
        assert "lat" not in offline_server.requests[0].url.params

    @pytest.mark.asyncio
    async def test_find_weather_station(self, snapshot: SnapshotAssertion) -> None:
        assert json.loads(await server.find_weather_station("Aachen")) == snapshot


class TestToolErrors:
    """Tools report API failures as a JSON error instead of raising."""

    @pytest.mark.asyncio
    async def test_api_error_becomes_json_error(
        self, monkeypatch: pytest.MonkeyPatch, make_client: ClientFactory
    ) -> None:
        client, _ = make_client(lambda _request: httpx.Response(404))
        monkeypatch.setattr(server, "client", client)

        data = json.loads(await server.get_current_weather("Aachen"))

        assert data == {"error": "No weather data found for the given location."}
