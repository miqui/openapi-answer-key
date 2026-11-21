"""The OpenRouter chat client, against a fake HTTP transport. No network."""

import json

import httpx
import pytest

from answer_key import agent
from answer_key.agent import AgentError, OpenRouterChat, system_prompt

pytestmark = pytest.mark.anyio

KEY = "sk-or-v1-test-key"
ANSWER = {"model": "vendor/model-20261101", "choices": [{"message": {"role": "assistant", "content": "Hello."}}]}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def instant(seconds):
        return None

    monkeypatch.setattr(agent.asyncio, "sleep", instant)


def chat_with(handler):
    return OpenRouterChat(KEY, "vendor/model", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_sends_model_messages_and_tools_and_returns_the_reported_model_id():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=ANSWER)

    tools = [{"type": "function", "function": {"name": "t", "description": "d", "parameters": {"type": "object"}}}]
    message, model = await chat_with(handler).complete([{"role": "user", "content": "hi"}], tools)

    assert seen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert seen["authorization"] == f"Bearer {KEY}"
    assert seen["body"] == {"model": "vendor/model", "messages": [{"role": "user", "content": "hi"}], "tools": tools}
    assert message == {"role": "assistant", "content": "Hello."}
    assert model == "vendor/model-20261101"  # what the API says served the request, not the slug we asked for


async def test_retries_rate_limits_and_server_errors():
    statuses = iter([429, 503, 200])

    def handler(request):
        status = next(statuses)
        return httpx.Response(status, json=ANSWER if status == 200 else {"error": {"message": "busy"}})

    message, _ = await chat_with(handler).complete([], [])
    assert message["content"] == "Hello."


async def test_gives_up_after_three_attempts():
    with pytest.raises(AgentError, match="failed after 3 attempts \\(HTTP 503\\)"):
        await chat_with(lambda request: httpx.Response(503)).complete([], [])


async def test_network_failure_is_reported_without_the_key():
    def handler(request):
        raise httpx.ConnectError("no route to host")

    with pytest.raises(AgentError) as error:
        await chat_with(handler).complete([], [])
    assert "network error: ConnectError" in str(error.value)
    assert KEY not in str(error.value)


async def test_client_error_is_not_retried_and_carries_the_api_message():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(401, json={"error": {"message": "No auth credentials found"}})

    with pytest.raises(AgentError, match="HTTP 401: No auth credentials found") as error:
        await chat_with(handler).complete([], [])
    assert len(calls) == 1
    assert KEY not in str(error.value)


async def test_ok_status_with_an_error_body_is_an_error():
    def handler(request):
        return httpx.Response(200, json={"error": {"message": "vendor/model is not a valid model ID"}})

    with pytest.raises(AgentError, match="is not a valid model ID"):
        await chat_with(handler).complete([], [])


def test_system_prompt_states_the_weekday_date_and_scopes_and_nothing_about_flights():
    prompt = system_prompt("Skylark Flights API", "2026-11-30", ["bookings:read", "flights:read"])
    assert "Today is Monday, 2026-11-30." in prompt
    assert "these OAuth scopes: bookings:read, flights:read." in prompt
    for domain_word in ("flight number", "booking reference", "cancel", "refund", "cents"):
        assert domain_word not in prompt
