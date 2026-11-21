"""A stand-in for the chat model, for tests only. It follows a script instead of thinking.

It speaks the same chat-completions message shapes as the real model, so the
agent loop, the MCP client and the server are all exercised for real. Only the
decisions are scripted.
"""

from __future__ import annotations

import json
from typing import Any

MODEL_ID = "test/scripted-agent"


class ScriptedChat:
    """Maps a user request to the tool calls to make, one per turn, then a closing message."""

    def __init__(self, scripts: dict[str, list[tuple[str, dict[str, Any]]]], closing: str = "Done."):
        self.scripts = scripts
        self.closing = closing

    async def complete(self, messages: list[dict], tools: list[dict]) -> tuple[dict, str]:
        request = next(message["content"] for message in messages if message["role"] == "user")
        script = self.scripts.get(request, [])
        turn = sum(1 for message in messages if message["role"] == "assistant")
        if turn < len(script):
            name, arguments = script[turn]
            call = {"id": f"call_{turn}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
            return {"role": "assistant", "content": None, "tool_calls": [call]}, MODEL_ID
        return {"role": "assistant", "content": self.closing}, MODEL_ID


def golden_scripts(cases: list[dict[str, Any]]) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """Scripts for an agent that does exactly what every case expects."""
    return {
        case["user_request"]: [(call["tool"], call["arguments"]) for call in case["expect"]["calls"]] for case in cases
    }


JEV_MODEL_ID = "test/scripted-jev"


class ScriptedJudge:
    """A stand-in for Jev: answers every question with a fixed probability and keeps what it was sent."""

    def __init__(self, probabilities: dict[str, float | None] | None = None, default: float = 0.95):
        self.probabilities = probabilities or {}
        self.default = default
        self.requests: list[tuple[Any, dict[str, Any]]] = []

    async def ask(self, state: Any, questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
        self.requests.append((state, questions))
        return {"model": JEV_MODEL_ID, "answers": {key: self.probabilities.get(key, self.default) for key in questions}}
