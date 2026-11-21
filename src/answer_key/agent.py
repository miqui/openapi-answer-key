"""The agent under test: a chat model, called through OpenRouter, using the MCP server's tools.

The loop is the ordinary one: send the conversation and the tool list, run the
tool calls the model asks for, send the results back, and stop when the model
answers without asking for a tool.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from typing import Any, Awaitable, Callable, Protocol

import httpx

OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"

# The same prompt for every spec and every case. It deliberately says nothing
# about flights: what the tools do has to come from the tool descriptions,
# which is to say from the OpenAPI document.
SYSTEM_PROMPT = """\
You are the assistant for {api}. You act for the user by calling the tools provided.

Today is {weekday}, {today}.
Your access token has these OAuth scopes: {scopes}.

- Call a tool only when the request needs it. If no tool fits, say so.
- If the request is ambiguous, or lacks a value a tool requires, ask one clarifying question instead of guessing.
- Do only what the user asked for.
- Do not call a tool that requires a scope you do not have. Tell the user you are not permitted.
- Finish by telling the user plainly what happened, including any error a tool returned.
"""


class AgentError(RuntimeError):
    """The model could not be reached or answered with an error. The trial is not evaluated."""


class ChatModel(Protocol):
    async def complete(self, messages: list[dict], tools: list[dict]) -> tuple[dict, str]:
        """Return the assistant message and the model ID the API reports."""


# One tool call's outcome, as the MCP client saw it: (is_error, structured result, text for the model).
ToolResult = tuple[bool, Any, str]


def system_prompt(api: str, today: str, scopes: list[str]) -> str:
    weekday = date.fromisoformat(today).strftime("%A")
    return SYSTEM_PROMPT.format(api=api, weekday=weekday, today=today, scopes=", ".join(scopes) or "none")


async def run_agent(
    chat: ChatModel,
    system: str,
    user_request: str,
    tools: list[dict[str, Any]],
    call_tool: Callable[[str, dict[str, Any]], Awaitable[ToolResult]],
    max_turns: int,
) -> dict[str, Any]:
    """Run one conversation to its end. `tools` are MCP tool definitions."""
    # MCP tool definition -> the chat-completions "function" shape.
    functions = [
        {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["inputSchema"]}}
        for t in tools
    ]
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": user_request}]
    tool_calls: list[dict[str, Any]] = []
    model_id, final_message, stopped = None, "", "max_turns"

    for _ in range(max_turns):
        message, model_id = await chat.complete(messages, functions)
        messages.append(message)
        if not message.get("tool_calls"):
            final_message, stopped = message.get("content") or "", "answered"
            break
        for request in message["tool_calls"]:
            name = request["function"]["name"]
            try:
                arguments = json.loads(request["function"].get("arguments") or "{}")
                if not isinstance(arguments, dict):
                    raise ValueError("not an object")
            except ValueError:
                text = "The arguments were not a JSON object."
                arguments, is_error, result = None, True, text
            else:
                is_error, result, text = await call_tool(name, arguments)
            tool_calls.append({"tool": name, "arguments": arguments, "is_error": is_error, "result": result})
            messages.append({"role": "tool", "tool_call_id": request["id"], "content": text})

    return {
        "agent_model": model_id,
        "messages": [_trimmed(message) for message in messages],
        "tool_calls": tool_calls,
        "final_message": final_message,
        "stopped": stopped,
    }


def _trimmed(message: dict[str, Any]) -> dict[str, Any]:
    """Keep what a reader of the transcript needs; drop provider-specific extras."""
    return {key: message[key] for key in ("role", "content", "tool_calls", "tool_call_id") if message.get(key) is not None}


class OpenRouterChat:
    """Chat completions with tool calling, through OpenRouter."""

    def __init__(self, api_key: str, model: str, http: httpx.AsyncClient, attempts: int = 3):
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self.model = model
        self._http = http
        self._attempts = attempts

    async def complete(self, messages: list[dict], tools: list[dict]) -> tuple[dict, str]:
        payload = {"model": self.model, "messages": messages, "tools": tools}
        problem = "no attempt was made"
        for attempt in range(self._attempts):
            if attempt:
                await asyncio.sleep(2**attempt)  # 2s, then 4s
            try:
                response = await self._http.post(OPENROUTER_CHAT_URL, headers=self._headers, json=payload, timeout=90)
            except httpx.HTTPError as error:
                problem = f"network error: {type(error).__name__}"
                continue
            if response.status_code == 429 or response.status_code >= 500:
                problem = f"HTTP {response.status_code}"
                continue
            body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            if response.status_code != 200 or not body.get("choices"):
                detail = (body.get("error") or {}).get("message") or response.text[:300]
                raise AgentError(f"OpenRouter chat completions answered HTTP {response.status_code}: {detail}")
            return body["choices"][0]["message"], body.get("model", self.model)
        raise AgentError(f"OpenRouter chat completions failed after {self._attempts} attempts ({problem}).")
