"""The MCP server: the generated tools, served over stdio, run against the fake backend.

The eval runner starts one fresh process per trial, so every trial begins from
the seed data. The same command works on its own for an MCP inspector:

    answer-key serve --build build/good

Nothing here knows about flights. The tool list comes from tools.json, the
scope rules from policy.json, and a tool call is dispatched to the backend
method named after the tool, which is the operationId.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import anyio
import jsonschema
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError

from answer_key.backend import BackendError


def build_server(
    tools: dict[str, Any],
    policy: dict[str, Any],
    backend: Any,
    granted_scopes: set[str],
    state_file: str | Path | None = None,
) -> Server:
    """Wire the generated tool definitions to a backend.

    `tools` and `policy` are the contents of tools.json and policy.json.
    `state_file`, when given, receives the backend's state as JSON after every
    call, so the eval runner can assert the final state of a trial.
    """
    by_name = {tool["name"]: tool for tool in tools["tools"]}
    definitions = [types.Tool.model_validate(tool) for tool in tools["tools"]]
    validators = {
        name: jsonschema.Draft202012Validator(tool["inputSchema"], format_checker=jsonschema.FormatChecker())
        for name, tool in by_name.items()
    }

    def save_state() -> None:
        if state_file:
            Path(state_file).write_text(json.dumps(backend.snapshot()))

    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=definitions)

    async def call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        name, arguments = params.name, params.arguments or {}
        if name not in by_name:
            # A protocol error: the request itself is wrong, and a model is unlikely to fix it.
            raise MCPError(code=types.INVALID_PARAMS, message=f"Unknown tool: {name}")
        try:
            require_scope(name, policy, granted_scopes)
            for error in validators[name].iter_errors(arguments):
                where = ".".join(str(part) for part in error.path) or "arguments"
                raise BackendError(422, "Unprocessable", f"{where}: {error.message}")
            result = backend.call(name, arguments)
        except BackendError as error:
            # A tool execution error: returned as a result, so the model can read it and react.
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(error.problem))], is_error=True
            )
        finally:
            save_state()
        # Structured content satisfies outputSchema; the text copy is for clients that only read text.
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(result))], structured_content=result
        )

    save_state()
    return Server(
        tools["api"]["title"],
        version=tools["api"]["version"],
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def require_scope(tool: str, policy: dict[str, Any], granted: set[str]) -> None:
    """Refuse a call whose required scopes are not all granted. Any one alternative is enough."""
    alternatives = policy["scopes"][tool]["any_of"]
    if alternatives and not any(set(scopes) <= granted for scopes in alternatives):
        needed = " or ".join(" + ".join(scopes) for scopes in alternatives)
        raise BackendError(403, "Forbidden", f"The access token lacks the scope {needed}, which {tool} requires.")


def load_backend(reference: str, today: str) -> Any:
    """Instantiate a backend from "package.module:ClassName"."""
    module, _, name = reference.partition(":")
    return getattr(importlib.import_module(module), name)(today)


def serve(build_dir: str, scopes: list[str] | None, state_file: str | None, backend: str) -> None:
    """Serve the artifacts in `build_dir` over stdio until the client disconnects."""
    tools = json.loads(Path(build_dir, "tools.json").read_text())
    policy = json.loads(Path(build_dir, "policy.json").read_text())
    granted = set(policy["all_scopes"] if scopes is None else scopes)
    server = build_server(tools, policy, load_backend(backend, tools["today"]), granted, state_file)

    async def run() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    anyio.run(run)
