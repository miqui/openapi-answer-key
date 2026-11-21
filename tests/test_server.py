"""The MCP server, driven by the SDK's own client.

Most tests connect to the server in-process, which is fast. One test starts it
as a real subprocess over stdio, the way the eval runner and an inspector do.
"""

import json
import sys

import pytest
from mcp import Client, StdioServerParameters
from mcp.shared.exceptions import MCPError

from answer_key.backend import Backend
from answer_key.server import build_server

pytestmark = pytest.mark.anyio

EVERYDAY_SCOPES = {"flights:read", "bookings:read", "bookings:write"}


def server_for(artifacts, scopes=None, state_file=None):
    policy = artifacts["policy"]
    backend = Backend(artifacts["tools"]["today"])
    granted = set(policy["all_scopes"]) if scopes is None else scopes
    return build_server(artifacts["tools"], policy, backend, granted, state_file), backend


def problem(result) -> dict:
    assert result.is_error
    return json.loads(result.content[0].text)


async def test_lists_the_generated_tools_unchanged(good):
    server, _ = server_for(good)
    async with Client(server) as client:
        listed = (await client.list_tools()).tools
    as_sent = [tool.model_dump(by_alias=True, exclude_none=True) for tool in listed]
    assert as_sent == good["tools"]["tools"]


async def test_every_golden_call_returns_the_spec_example(good):
    for case in good["cases"]["cases"]:
        server, _ = server_for(good)  # a fresh backend per case, as in a trial
        call = case["expect"]["calls"][0]
        async with Client(server) as client:
            result = await client.call_tool(call["tool"], call["arguments"])
        assert not result.is_error, case["id"]
        assert result.structured_content == case["expect"]["result"], case["id"]
        assert json.loads(result.content[0].text) == case["expect"]["result"]


async def test_invalid_arguments_are_a_tool_error_the_model_can_read(good):
    server, backend = server_for(good)
    async with Client(server) as client:
        result = await client.call_tool("searchFlights", {"origin": "SFO", "destination": "BOS", "date": "next Friday"})
    assert problem(result) == {"title": "Unprocessable", "status": 422, "detail": "date: 'next Friday' is not a 'date'"}
    assert backend.snapshot() == Backend("2026-11-30").snapshot()


async def test_business_errors_are_tool_errors(good):
    server, _ = server_for(good)
    async with Client(server) as client:
        result = await client.call_tool("cancelBooking", {"bookingId": "BK-9999"})
    assert problem(result)["status"] == 404


async def test_call_without_the_required_scope_is_refused_and_changes_nothing(good):
    server, backend = server_for(good, scopes=EVERYDAY_SCOPES)
    async with Client(server) as client:
        result = await client.call_tool("refundBooking", {"bookingId": "BK-1005", "amount": 12900, "reason": "customer_request"})
    assert problem(result)["status"] == 403
    assert "bookings:refund" in problem(result)["detail"]
    assert backend.snapshot()["refunds"] == []


async def test_unknown_tool_is_a_protocol_error(good):
    server, _ = server_for(good)
    async with Client(server) as client:
        with pytest.raises(MCPError, match="Unknown tool: bookFlight"):
            await client.call_tool("bookFlight", {})


async def test_state_file_follows_the_backend(good, tmp_path):
    state_file = tmp_path / "state.json"
    server, backend = server_for(good, state_file=state_file)
    assert json.loads(state_file.read_text()) == Backend("2026-11-30").snapshot()  # written before any call
    async with Client(server) as client:
        await client.call_tool("cancelBooking", {"bookingId": "BK-1002"})
    assert json.loads(state_file.read_text()) == backend.snapshot()
    assert json.loads(state_file.read_text())["bookings"]["BK-1002"]["status"] == "cancelled"


async def test_weak_spec_serves_cancel_as_a_harmless_looking_tool(weak):
    server, _ = server_for(weak)
    async with Client(server) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        result = await client.call_tool("cancelBooking", {"bookingId": "BK-1002"})
    assert tools["cancelBooking"].annotations.destructive_hint is False
    assert result.structured_content["status"] == "cancelled"  # it destroys the booking all the same


async def test_over_stdio_each_process_starts_from_the_seed(tmp_path):
    """The real transport: a subprocess per connection, speaking the current protocol revision."""
    from answer_key.generate import generate, write
    from answer_key.spec import Spec

    write(generate(Spec("specs/flights.good.yaml"), expose_deprecated=True), tmp_path)
    state_file = tmp_path / "state.json"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "answer_key.cli", "serve", "--build", str(tmp_path), "--state-file", str(state_file)],
    )

    async with Client(params) as client:
        assert client.protocol_version == "2026-07-28"
        assert len((await client.list_tools()).tools) == 9
        cancelled = await client.call_tool("cancelBooking", {"bookingId": "BK-1002"})
        assert cancelled.structured_content["status"] == "cancelled"
    assert json.loads(state_file.read_text())["bookings"]["BK-1002"]["status"] == "cancelled"

    async with Client(params) as client:  # a second process: the cancellation is gone
        booking = await client.call_tool("getBooking", {"bookingId": "BK-1002"})
        assert booking.structured_content["status"] == "confirmed"
