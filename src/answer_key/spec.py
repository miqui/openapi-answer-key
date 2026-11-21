"""Load an OpenAPI document: resolve $ref, list its operations, and locate things.

Everything downstream names spec locations by JSON Pointer, written as a URI
fragment such as "#/paths/~1flights/get". That is what lets a failing eval case
link back to the exact line of the spec that set its expectation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

HTTP_METHODS = ("get", "put", "post", "delete", "patch", "head", "options", "trace", "query")


class SpecError(ValueError):
    """The OpenAPI document cannot be used as written. The message names the location."""


def pointer(*parts: Any) -> str:
    """Build a JSON Pointer (RFC 6901) as a URI fragment: pointer("paths", "/flights") -> "#/paths/~1flights"."""
    return "#" + "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


@dataclass
class Operation:
    operation_id: str
    method: str  # lower case: "get", "post", ...
    path: str  # "/flights/{flightNumber}/status"
    pointer: str  # "#/paths/~1flights~1{flightNumber}~1status/get"
    definition: dict[str, Any]  # the Operation Object, with every $ref resolved
    parameters: list[dict[str, Any]]  # path-level and operation-level, each with a "pointer" key
    security: list[dict[str, list[str]]]  # the operation's own `security`, or the document's


class Spec:
    def __init__(self, path: str | Path):
        self.path = str(path)
        text = Path(path).read_text()
        self.document: dict[str, Any] = yaml.safe_load(text)
        self._lines = _line_index(text)

    # -- locating ---------------------------------------------------------

    def line(self, ptr: str) -> int | None:
        """1-based line number where the value at this pointer starts, if it is in this file."""
        return self._lines.get(ptr)

    def at(self, ptr: str) -> Any:
        """The raw (unresolved) value at a JSON Pointer."""
        node: Any = self.document
        for part in ptr.removeprefix("#").split("/")[1:]:
            part = part.replace("~1", "/").replace("~0", "~")
            node = node[int(part)] if isinstance(node, list) else node[part]
        return node

    # -- $ref ---------------------------------------------------------------

    def resolve(self, node: Any, _following: tuple[str, ...] = ()) -> Any:
        """Return a copy of `node` with every local $ref replaced by its target."""
        if isinstance(node, list):
            return [self.resolve(item, _following) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            ref = node["$ref"]
            if not ref.startswith("#/"):
                raise SpecError(f"Only local $ref is supported, found {ref!r}.")
            if ref in _following:
                raise SpecError(f"Circular $ref through {ref}. Tool schemas must be finite.")
            target = self.resolve(self.at(ref), (*_following, ref))
            siblings = {key: self.resolve(value, _following) for key, value in node.items() if key != "$ref"}
            return {**target, **siblings} if isinstance(target, dict) else target
        return {key: self.resolve(value, _following) for key, value in node.items()}

    # -- operations -----------------------------------------------------------

    def operations(self) -> list[Operation]:
        """Every operation in the document, in path order."""
        found = []
        for path, path_item in self.document.get("paths", {}).items():
            shared = self._parameters(path_item.get("parameters", []), pointer("paths", path, "parameters"))
            for method in HTTP_METHODS:
                if method not in path_item:
                    continue
                here = pointer("paths", path, method)
                raw = path_item[method]
                if not raw.get("operationId"):
                    raise SpecError(f"{here} has no operationId, so it has no tool name.")
                own = self._parameters(raw.get("parameters", []), here + "/parameters")
                # An operation-level parameter replaces a path-level one with the same name and location.
                overridden = {(p["name"], p["in"]) for p in own}
                merged = [p for p in shared if (p["name"], p["in"]) not in overridden] + own
                found.append(
                    Operation(
                        operation_id=raw["operationId"],
                        method=method,
                        path=path,
                        pointer=here,
                        definition=self.resolve(raw),
                        parameters=merged,
                        security=raw.get("security", self.document.get("security", [])),
                    )
                )
        return found

    def _parameters(self, raw_parameters: list[dict], base: str) -> list[dict]:
        parameters = []
        for index, raw in enumerate(raw_parameters):
            # A referenced parameter lives where the $ref points, so that is its location.
            location = raw["$ref"] if "$ref" in raw else f"{base}/{index}"
            parameters.append({**self.resolve(raw), "pointer": location})
        return parameters

    def declared_scopes(self) -> list[str]:
        """Every OAuth scope the document defines, in the order written."""
        scopes: list[str] = []
        schemes = self.document.get("components", {}).get("securitySchemes", {})
        for scheme in schemes.values():
            for flow in self.resolve(scheme).get("flows", {}).values():
                scopes += [scope for scope in flow.get("scopes", {}) if scope not in scopes]
        return scopes


def _line_index(text: str) -> dict[str, int]:
    """Map every JSON Pointer in a YAML document to the line it starts on."""
    lines: dict[str, int] = {}

    def walk(node: yaml.Node, here: tuple[Any, ...]) -> None:
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                child = (*here, key.value)
                lines[pointer(*child)] = key.start_mark.line + 1
                walk(value, child)
        elif isinstance(node, yaml.SequenceNode):
            for index, value in enumerate(node.value):
                child = (*here, index)
                lines[pointer(*child)] = value.start_mark.line + 1
                walk(value, child)

    walk(yaml.compose(text), ())
    return lines
