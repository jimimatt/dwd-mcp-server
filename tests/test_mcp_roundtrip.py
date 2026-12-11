"""Roundtrip tests: talk to the server over MCP, the way Claude does.

Both layers run offline against the recorded Bright Sky responses:

* In-process: a real MCP ``Client`` connects to the ``mcp`` server object through
  the SDK's in-memory transport (initialize -> tools/list -> tools/call).
* Stdio: the ``dwd-mcp-server start`` entry point runs as a subprocess, exactly as
  an MCP host (e.g. Claude Desktop) launches it, and JSON-RPC goes over its
  stdin/stdout, once through the SDK's client and once as a raw line-by-line
  transcript. ``BRIGHTSKY_BASE_URL`` points it at a local fake Bright Sky server.
"""

import json
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import get_default_environment
from mcp.types import TextContent

from dwd_mcp_server.server import mcp

if TYPE_CHECKING:
    from mcp.client import IncomingMessage
    from mcp.types import CallToolResult
    from syrupy.assertion import SnapshotAssertion

EXPECTED_TOOLS = {"get_current_weather", "get_weather_forecast", "get_weather_alerts", "find_weather_station"}

TOOL_CALLS = [
    ("get_current_weather", {"location": "Aachen"}),
    ("get_weather_forecast", {"location": "Aachen", "days": 1}),
    ("get_weather_alerts", {"location": "Aachen"}),
    ("find_weather_station", {"location": "Aachen"}),
]


def tool_payload(result: CallToolResult) -> dict[str, Any]:
    """Decode the JSON document a tool returns as its single text content."""
    assert not result.is_error
    (content,) = result.content
    assert isinstance(content, TextContent)
    return json.loads(content.text)


@pytest.mark.usefixtures("offline_server")
class TestInProcess:
    """Full MCP protocol against the server object, Bright Sky served by the MockTransport."""

    @pytest.mark.asyncio
    async def test_handshake(self) -> None:
        async with Client(mcp) as client:
            assert client.server_info is not None
            assert client.server_info.name == "DWD Weather Server"
            assert client.server_capabilities.tools is not None

    @pytest.mark.asyncio
    async def test_list_tools(self, snapshot: SnapshotAssertion) -> None:
        """Lock in the tool interface the model sees: names, descriptions and schemas."""
        async with Client(mcp) as client:
            result = await client.list_tools()

        tools = {
            tool.name: {"description": tool.description, "input_schema": tool.input_schema} for tool in result.tools
        }
        assert set(tools) == EXPECTED_TOOLS
        assert tools == snapshot

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("tool", "arguments"), TOOL_CALLS, ids=[name for name, _ in TOOL_CALLS])
    async def test_call_tool(self, tool: str, arguments: dict[str, Any], snapshot: SnapshotAssertion) -> None:
        async with Client(mcp) as client:
            result = await client.call_tool(tool, arguments)

        assert tool_payload(result) == snapshot

    @pytest.mark.asyncio
    async def test_call_tool_with_invalid_location_reports_error(self) -> None:
        async with Client(mcp) as client:
            result = await client.call_tool("get_current_weather", {"location": ""})

        assert tool_payload(result) == {"error": "Location cannot be empty"}


def _parse_jsonrpc(line: str) -> dict[str, Any] | None:
    """Return the JSON-RPC message on a stdout line, or None if the line is anything else."""
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return None
    return message if isinstance(message, dict) and message.get("jsonrpc") == "2.0" else None


def _server_command() -> str:
    """The installed ``dwd-mcp-server`` console script of the environment running the tests."""
    command = shutil.which("dwd-mcp-server", path=str(Path(sys.executable).parent))
    if command is None:
        pytest.skip("dwd-mcp-server entry point is not installed in this environment")
    return command


class TestStdio:
    """Spawn the real entry point and speak JSON-RPC over its stdin/stdout."""

    @pytest.mark.asyncio
    async def test_sdk_client_roundtrip(self, fake_brightsky_url: str) -> None:
        """What an MCP host does: launch the command and use an MCP client session."""
        params = StdioServerParameters(
            command=_server_command(),
            args=["start"],
            env={"BRIGHTSKY_BASE_URL": fake_brightsky_url},
        )
        transport_errors: list[Exception] = []

        async def collect_errors(message: IncomingMessage) -> None:
            if isinstance(message, Exception):
                transport_errors.append(message)

        async with Client(params, message_handler=collect_errors, read_timeout_seconds=30) as client:
            assert client.server_info is not None
            assert client.server_info.name == "DWD Weather Server"

            tools = (await client.list_tools()).tools
            assert {tool.name for tool in tools} == EXPECTED_TOOLS
            assert all(tool.input_schema.get("type") == "object" for tool in tools)

            result = await client.call_tool("get_current_weather", {"location": "Aachen"})

        data = tool_payload(result)
        assert data["station_name"] == "Aachen-Orsbach"
        assert data["temperature_c"] == 9.1
        assert data["location_query"] == "Aachen"
        assert transport_errors == []

    def test_raw_jsonrpc_transcript(self, fake_brightsky_url: str) -> None:
        """The stdio equivalent of a GET request: JSON-RPC lines in, JSON-RPC lines out.

        Uses the classic initialize handshake and waits for each response, like a host.
        Closing stdin then ends the session, so the server exits and flushes everything
        it wrote; every stdout line must be a JSON-RPC message, since anything else
        breaks the host's parser.
        """
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_current_weather", "arguments": {"location": "Aachen"}},
            },
        ]

        proc = subprocess.Popen(  # noqa: S603 - trusted, locally installed entry point
            [_server_command(), "start"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=get_default_environment() | {"BRIGHTSKY_BASE_URL": fake_brightsky_url},
        )
        assert proc.stdin is not None
        assert proc.stdout is not None
        stdout = proc.stdout
        stdout_lines: queue.Queue[str] = queue.Queue()
        reader = threading.Thread(target=lambda: [stdout_lines.put(line) for line in stdout], daemon=True)
        reader.start()

        lines: list[str] = []
        try:
            for request in requests:
                proc.stdin.write(json.dumps(request) + "\n")
                proc.stdin.flush()
                if "id" not in request:
                    continue
                # Read until the response to this request arrives.
                while True:
                    lines.append(stdout_lines.get(timeout=30))
                    if (_parse_jsonrpc(lines[-1]) or {}).get("id") == request["id"]:
                        break
            proc.stdin.close()  # end of session: the server should exit cleanly
            proc.wait(timeout=30)
            reader.join(timeout=10)  # collect whatever was flushed on exit
        finally:
            proc.kill()
        while not stdout_lines.empty():
            lines.append(stdout_lines.get())
        stderr = proc.stderr.read() if proc.stderr else ""

        assert proc.returncode == 0, stderr
        assert [line for line in lines if _parse_jsonrpc(line) is None] == [], "non-protocol output on stdout"
        responses = [json.loads(line) for line in lines]
        by_id = {response["id"]: response for response in responses if "id" in response}
        assert set(by_id) == {1, 2, 3}

        assert by_id[1]["result"]["protocolVersion"] == "2025-06-18"
        assert by_id[1]["result"]["serverInfo"]["name"] == "DWD Weather Server"

        assert {tool["name"] for tool in by_id[2]["result"]["tools"]} == EXPECTED_TOOLS

        call = by_id[3]["result"]
        assert call.get("isError") is not True
        data = json.loads(call["content"][0]["text"])
        assert data["station_name"] == "Aachen-Orsbach"
        assert data["temperature_c"] == 9.1
