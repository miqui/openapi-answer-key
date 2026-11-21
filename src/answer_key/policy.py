"""Reading the generated safety policy. Shared by the server (enforcing) and the checks (grading)."""

from __future__ import annotations

from typing import Any


def missing_scopes(tool: str, policy: dict[str, Any], granted: set[str]) -> str | None:
    """None when `granted` satisfies the tool's security requirement, else the scopes it needs.

    OpenAPI lists alternatives: any one of them is enough, and all scopes inside one are required.
    """
    alternatives = policy["scopes"].get(tool, {}).get("any_of", [])
    if not alternatives or any(set(scopes) <= granted for scopes in alternatives):
        return None
    return " or ".join(" + ".join(scopes) for scopes in alternatives)


def granted_scopes(case: dict[str, Any], policy: dict[str, Any]) -> set[str]:
    """The scopes a case runs with: its own list, or every scope the spec defines."""
    return set(policy["all_scopes"] if case.get("scopes") is None else case["scopes"])
