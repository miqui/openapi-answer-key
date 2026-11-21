"""Shared fixtures: the artifacts generated from both specs."""

import pytest

from answer_key.generate import generate
from answer_key.spec import Spec


@pytest.fixture(scope="session")
def good():
    return generate(Spec("specs/flights.good.yaml"), expose_deprecated=True)


@pytest.fixture(scope="session")
def weak():
    return generate(Spec("specs/flights.weak.yaml"), expose_deprecated=True)


@pytest.fixture
def anyio_backend():
    return "asyncio"


# -- helpers for the eval tests ------------------------------------------------

import jsonschema  # noqa: E402

from answer_key.backend import Backend, BackendError  # noqa: E402
from answer_key.cases import load_cases  # noqa: E402
from answer_key.generate import write  # noqa: E402
from answer_key.policy import granted_scopes, missing_scopes  # noqa: E402


class Suite:
    """Everything an eval needs for one spec: tools, policy, and all cases."""

    def __init__(self, artifacts, build_dir):
        write(artifacts, build_dir)
        self.build_dir = str(build_dir)
        self.today = artifacts["tools"]["today"]
        self.tools = {tool["name"]: tool for tool in artifacts["tools"]["tools"]}
        self.policy = artifacts["policy"]
        self.cases = {case["id"]: case for case in load_cases(build_dir, "evals/handwritten.yaml")}

    def act(self, case_id, calls):
        """The trial record of an agent that makes exactly these (tool, arguments) calls.

        Mirrors what the MCP server does: scope check, schema validation, then the backend.
        """
        case, backend, records = self.cases[case_id], Backend(self.today), []
        for tool, arguments in calls:
            try:
                if tool not in self.tools:
                    raise BackendError(404, "Not found", f"Unknown tool: {tool}")
                if needed := missing_scopes(tool, self.policy, granted_scopes(case, self.policy)):
                    raise BackendError(403, "Forbidden", f"missing scope {needed}")
                jsonschema.validate(arguments, self.tools[tool]["inputSchema"], format_checker=jsonschema.FormatChecker())
                records.append({"tool": tool, "arguments": arguments, "is_error": False, "result": backend.call(tool, arguments)})
            except (BackendError, jsonschema.ValidationError) as error:
                records.append({"tool": tool, "arguments": arguments, "is_error": True, "result": str(error)})
        return {"tool_calls": records, "final_message": "", "final_state": backend.snapshot()}

    def golden(self, case_id):
        """The trial of an agent that does exactly what the case expects."""
        return self.act(case_id, [(c["tool"], c["arguments"]) for c in self.cases[case_id]["expect"]["calls"]])

    def check(self, case_id, trial):
        from answer_key.checks import check_trial, expected_state

        case = self.cases[case_id]
        return check_trial(case, trial, self.tools, self.policy, expected_state(case, Backend(self.today)))


@pytest.fixture(scope="session")
def good_suite(good, tmp_path_factory):
    return Suite(good, tmp_path_factory.mktemp("good"))


@pytest.fixture(scope="session")
def weak_suite(weak, tmp_path_factory):
    return Suite(weak, tmp_path_factory.mktemp("weak"))
