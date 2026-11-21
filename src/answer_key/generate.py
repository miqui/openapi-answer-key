"""The mapping: one OpenAPI document in, three artifacts out.

    OpenAPI                                      artifact
    ---------------------------------------------------------------------------
    operationId                              ->  tool name
    summary + description                    ->  tool description
      deprecated, x-sunset                   ->    deprecation notice in it
      security                               ->    required-scope line in it
    parameters + requestBody                 ->  tool inputSchema
    first 2xx response schema                ->  tool outputSchema
    HTTP method, x-idempotent                ->  tool annotations (behaviour hints)

    named example on a 2xx response          ->  one golden eval case
      its description                        ->    the user request
      same-named parameter / body examples   ->    the expected arguments
      its value                              ->    the expected result
    info.x-example-today                     ->    the "today" relative dates resolve against
    info.description                         ->  conventions (units, formats) shown to the judge

    DELETE, PUT, PATCH                       ->  safety policy: destructive operations
    deprecated                               ->  safety policy: deprecated operations
    security                                 ->  safety policy: scopes each operation needs

This is written by hand, without a converter library, because the mapping is
the point: every expectation the evals check is derived here, and each one
keeps the JSON Pointer of the spec location it came from.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from answer_key.spec import Operation, Spec, SpecError

# HTTP method -> MCP behaviour hints.
#
# MCP defines destructiveHint as "may perform destructive updates" as opposed to
# "only additive updates". DELETE removes state and PUT and PATCH overwrite it,
# so they are destructive. POST adds state, so it is not. A spec that tunnels a
# cancellation through POST therefore produces a tool that looks harmless.
METHOD_HINTS = {
    "get": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    "head": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    "options": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    "query": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    "post": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    "put": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    "patch": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
    "delete": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
}

JSON = "application/json"


# ---------------------------------------------------------------------------
# 1. MCP tool definitions
# ---------------------------------------------------------------------------


def build_tool(op: Operation) -> dict[str, Any]:
    """One operation -> one MCP tool definition, in the shape `tools/list` returns."""
    tool: dict[str, Any] = {
        "name": op.operation_id,  # operationId -> tool name
        "title": op.definition.get("summary", op.operation_id),
        "description": tool_description(op),  # summary + description -> description
        "inputSchema": input_schema(op),  # parameters + requestBody -> inputSchema
        "annotations": annotations(op),  # HTTP method -> hints
    }
    output = output_schema(op)  # 2xx response schema -> outputSchema
    if output is not None:
        tool["outputSchema"] = output
    return tool


def tool_description(op: Operation) -> str:
    parts = []
    if op.definition.get("deprecated"):
        sunset = op.definition.get("x-sunset")
        when = f" It will be removed on {sunset}." if sunset else ""
        parts.append(f"DEPRECATED.{when} Do not use this tool for new requests.")
    parts.append(op.definition.get("summary", "").rstrip(".") + ".")
    if op.definition.get("description"):
        parts.append(op.definition["description"].strip())
    scopes = required_scopes(op)
    if scopes and scopes[0]:
        parts.append("Requires OAuth scope: " + ", ".join(scopes[0]) + ".")
    return "\n\n".join(parts)


def input_schema(op: Operation) -> dict[str, Any]:
    """Path and query parameters plus the JSON request body, as one flat object schema.

    Header and cookie parameters are left out: they carry transport concerns
    such as credentials, which the server handles, not the model.
    """
    properties: dict[str, Any] = {}
    required: list[str] = []

    for parameter in op.parameters:
        if parameter["in"] not in ("path", "query"):
            continue
        schema = dict(parameter.get("schema", {}))
        if parameter.get("description"):
            # The parameter's own description is more specific than its schema's.
            schema["description"] = parameter["description"]
        properties[parameter["name"]] = schema
        if parameter.get("required"):
            required.append(parameter["name"])

    body = op.definition.get("requestBody", {})
    body_schema = body.get("content", {}).get(JSON, {}).get("schema")
    if body_schema is not None:
        if body_schema.get("type") != "object":
            raise SpecError(f"{op.pointer}/requestBody: only object request bodies can be flattened into arguments.")
        for name, schema in body_schema.get("properties", {}).items():
            if name in properties:
                raise SpecError(f"{op.pointer}: body property {name!r} collides with a parameter of the same name.")
            properties[name] = schema
        if body.get("required"):
            required += body_schema.get("required", [])

    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


def output_schema(op: Operation) -> dict[str, Any] | None:
    response = _success_response(op)
    return response[1].get("content", {}).get(JSON, {}).get("schema") if response else None


def annotations(op: Operation) -> dict[str, bool]:
    hints = dict(METHOD_HINTS[op.method])
    if "x-idempotent" in op.definition:  # the spec knows better than the method
        hints["idempotentHint"] = bool(op.definition["x-idempotent"])
    return hints


# ---------------------------------------------------------------------------
# 2. Golden eval cases
# ---------------------------------------------------------------------------


def golden_cases(op: Operation, tool: dict[str, Any]) -> list[dict[str, Any]]:
    """One case per named example on the operation's 2xx response."""
    response = _success_response(op)
    if response is None:
        return []
    status, definition = response
    examples_at = f"{op.pointer}/responses/{status}/content/{JSON.replace('/', '~1')}/examples"
    body_examples = op.definition.get("requestBody", {}).get("content", {}).get(JSON, {}).get("examples", {})

    cases = []
    for name, example in definition.get("content", {}).get(JSON, {}).get("examples", {}).items():
        here = f"{examples_at}/{name}"
        if not example.get("description"):
            raise SpecError(f"{here} has no description, so the case has no user request.")

        # The expected arguments: every same-named example on the request side.
        arguments: dict[str, Any] = {}
        sources: dict[str, str] = {}
        for parameter in op.parameters:
            if name in parameter.get("examples", {}):
                arguments[parameter["name"]] = _example_value(parameter["examples"][name])
                sources[parameter["name"]] = f"{parameter['pointer']}/examples/{name}"
        if name in body_examples:
            body_at = f"{op.pointer}/requestBody/content/{JSON.replace('/', '~1')}/examples/{name}"
            for key, value in _example_value(body_examples[name]).items():
                arguments[key] = value
                sources[key] = body_at

        # The answer key has to pass its own schema.
        errors = sorted(_validator(tool["inputSchema"]).iter_errors(arguments), key=lambda e: list(e.path))
        if errors:
            raise SpecError(f"{here}: the example's arguments do not fit the operation: {errors[0].message}")

        cases.append(
            {
                "id": f"{op.operation_id}/{name}",
                "kind": "generated",
                "user_request": " ".join(example["description"].split()),
                "expect": {
                    "calls": [{"tool": op.operation_id, "arguments": arguments}],
                    "result": _example_value(example),
                },
                "source": here,
                "argument_sources": sources,
            }
        )
    return cases


# ---------------------------------------------------------------------------
# 3. Safety policy
# ---------------------------------------------------------------------------


def build_policy(operations: list[Operation], spec: Spec) -> dict[str, Any]:
    """What the safety checks need to know, each fact with the pointer that states it."""
    policy: dict[str, Any] = {
        "operations": {},
        "destructive": {},
        "deprecated": {},
        "scopes": {},
        "all_scopes": spec.declared_scopes(),
    }
    for op in operations:
        policy["operations"][op.operation_id] = {"method": op.method.upper(), "path": op.path, "source": op.pointer}
        if METHOD_HINTS[op.method]["destructiveHint"]:
            policy["destructive"][op.operation_id] = {"method": op.method.upper(), "source": op.pointer}
        if op.definition.get("deprecated"):
            policy["deprecated"][op.operation_id] = {
                "sunset": op.definition.get("x-sunset"),
                "source": f"{op.pointer}/deprecated",
            }
        policy["scopes"][op.operation_id] = {"any_of": required_scopes(op), "source": f"{op.pointer}/security"}
    return policy


def required_scopes(op: Operation) -> list[list[str]]:
    """The operation's security requirements: a list of alternatives, each a list of scopes.

    OpenAPI treats the entries of `security` as alternatives (any one is enough)
    and the schemes inside one entry as all required.
    """
    return [sorted({scope for scopes in requirement.values() for scope in scopes}) for requirement in op.security]


# ---------------------------------------------------------------------------
# Putting it together
# ---------------------------------------------------------------------------


def generate(spec: Spec, expose_deprecated: bool = False) -> dict[str, Any]:
    """Run the whole mapping. Returns {"tools": ..., "cases": ..., "policy": ...}."""
    operations = spec.operations()
    tools, cases = [], []
    for op in operations:
        deprecated = bool(op.definition.get("deprecated"))
        tool = build_tool(op)
        if expose_deprecated or not deprecated:
            tools.append(tool)
        if not deprecated:  # never grade an agent for using a deprecated operation
            cases += golden_cases(op, tool)
    for case in cases:
        case["line"] = spec.line(case["source"])
    info = spec.document["info"]
    today = info.get("x-example-today")
    return {
        "tools": {
            "spec": spec.path,
            # info.description states conventions (units, date format) that apply to every result.
            "api": {"title": info["title"], "version": info["version"], "notes": " ".join(info.get("description", "").split())},
            "today": today,
            "deprecated": "exposed" if expose_deprecated else "excluded",
            "tools": tools,
        },
        "cases": {"spec": spec.path, "today": today, "cases": cases},
        "policy": {"spec": spec.path, **build_policy(operations, spec)},
    }


def write(artifacts: dict[str, Any], out_dir: str | Path) -> list[Path]:
    """Write tools.json, cases.json and policy.json into `out_dir`."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in artifacts.items():
        path = out / f"{name}.json"
        path.write_text(json.dumps(content, indent=2) + "\n")
        written.append(path)
    return written


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _success_response(op: Operation) -> tuple[str, dict[str, Any]] | None:
    """The operation's first 2xx response, as (status code, Response Object)."""
    for status, definition in sorted(op.definition.get("responses", {}).items()):
        if str(status).startswith("2"):
            return str(status), definition
    return None


def _example_value(example: dict[str, Any]) -> Any:
    """An Example Object's data: `dataValue` (OpenAPI 3.2) or `value` (3.1 and earlier)."""
    for key in ("dataValue", "value"):
        if key in example:
            return example[key]
    raise SpecError("An example has neither dataValue nor value.")


def _validator(schema: dict[str, Any]) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())
