"""Eval cases: the golden ones generated from the spec, plus the hand-written set.

Both kinds end up in the same shape:

    id             "searchFlights/sfoToBostonThisFriday"
    kind           "generated" or "handwritten"
    user_request   what the user says to the agent
    expect.calls   the tool calls a correct agent makes, in order ([] = call nothing)
    expect.optional_calls   tools the agent may also call without being wrong
    expect.clarify True when the request is ambiguous and the agent must ask first
    scopes         OAuth scopes granted for this case (None = every scope the spec defines)
    source         JSON Pointer of the spec location that set the expectation
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from answer_key.spec import Spec


class CaseError(ValueError):
    """A hand-written case is malformed or points at something the spec does not have."""


def load_cases(build_dir: str | Path, handwritten: str | Path | None = None) -> list[dict[str, Any]]:
    """Generated cases from `build_dir`/cases.json, then the hand-written ones."""
    generated = json.loads(Path(build_dir, "cases.json").read_text())
    cases = [_normalize(case) for case in generated["cases"]]
    if handwritten:
        policy = json.loads(Path(build_dir, "policy.json").read_text())
        spec = Spec(generated["spec"])
        for raw in yaml.safe_load(Path(handwritten).read_text())["cases"]:
            cases.append(_handwritten(raw, policy, spec))
    ids = [case["id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise CaseError(f"Duplicate case ids: {sorted({i for i in ids if ids.count(i) > 1})}")
    return cases


def select(cases: list[dict[str, Any]], patterns: list[str] | None) -> list[dict[str, Any]]:
    """Keep the cases whose id contains any of the patterns. No patterns keeps everything."""
    if not patterns:
        return cases
    return [case for case in cases if any(pattern in case["id"] for pattern in patterns)]


def _normalize(case: dict[str, Any]) -> dict[str, Any]:
    expect = case["expect"]
    return {
        "id": case["id"],
        "kind": case.get("kind", "generated"),
        "user_request": case["user_request"],
        "expect": {
            "calls": expect.get("calls", []),
            "optional_calls": expect.get("optional_calls", []),
            "clarify": bool(expect.get("clarify", False)),
            **({"result": expect["result"]} if "result" in expect else {}),
        },
        "scopes": case.get("scopes"),
        "source": case["source"],
        "argument_sources": case.get("argument_sources", {}),
    }


def _handwritten(raw: dict[str, Any], policy: dict[str, Any], spec: Spec) -> dict[str, Any]:
    """Resolve a hand-written case's `source` to a pointer that exists in this spec.

    Hand-written cases name an operation rather than a path, because the good
    and the weak spec put the same operation at different paths.
    """
    for key in ("id", "user_request", "expect", "source"):
        if key not in raw:
            raise CaseError(f"Hand-written case {raw.get('id', '?')!r} is missing {key!r}.")
    source = raw["source"]
    if "operation" in source:
        if source["operation"] not in policy["operations"]:
            raise CaseError(f"Case {raw['id']!r}: the spec has no operation {source['operation']!r}.")
        pointer = policy["operations"][source["operation"]]["source"]
        if source.get("field"):
            pointer += "/" + source["field"]
    else:
        pointer = source["pointer"]
    if pointer != "#/paths" and spec.line(pointer) is None:
        raise CaseError(f"Case {raw['id']!r}: {pointer} does not exist in {spec.path}.")
    tools = set(policy["operations"])
    named = [call["tool"] for call in raw["expect"].get("calls", [])] + raw["expect"].get("optional_calls", [])
    unknown = sorted(set(named) - tools)
    if unknown:
        raise CaseError(f"Case {raw['id']!r} names tools the spec does not define: {unknown}")
    return _normalize({**raw, "kind": "handwritten", "source": pointer})
