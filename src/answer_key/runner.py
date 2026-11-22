"""The eval runner: every case, N times, each trial against its own fresh MCP server.

Running and scoring are separate on purpose:

    run_trials()  talks to the model and the server and returns raw trial records
    score()       grades raw records with the spec checks, using no network at all

A recording is just the raw records saved to a file, so replay mode is
`score()` applied to a file instead of to a live run.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from mcp import Client, StdioServerParameters
from mcp.shared.exceptions import MCPError

from answer_key import checks, judge
from answer_key.agent import AgentError, ChatModel, ToolResult, run_agent, system_prompt
from answer_key.cases import load_cases
from answer_key.policy import granted_scopes
from answer_key.server import load_backend
from answer_key.settings import Config
from answer_key.spec import Spec

DEFAULT_BACKEND = "answer_key.backend:Backend"


@dataclass
class Suite:
    """Everything derived from one spec that an eval needs."""

    build_dir: str
    spec_path: str
    api: str
    api_notes: str  # the spec's info.description: conventions such as "money is in cents"
    today: str
    tools: dict[str, dict[str, Any]]  # by tool name
    policy: dict[str, Any]
    cases: list[dict[str, Any]]


def load_suite(build_dir: str | Path, handwritten: str | Path | None) -> Suite:
    tools = json.loads(Path(build_dir, "tools.json").read_text())
    return Suite(
        build_dir=str(build_dir),
        spec_path=tools["spec"],
        api=tools["api"]["title"],
        api_notes=tools["api"].get("notes", ""),
        today=tools["today"],
        tools={tool["name"]: tool for tool in tools["tools"]},
        policy=json.loads(Path(build_dir, "policy.json").read_text()),
        cases=load_cases(build_dir, handwritten),
    )


# -- running ------------------------------------------------------------------


async def run_trial(
    suite: Suite, case: dict[str, Any], index: int, chat: ChatModel, config: Config, backend: str = DEFAULT_BACKEND
) -> dict[str, Any]:
    """One agent run against a freshly started server. Returns the raw trial record."""
    scopes = sorted(granted_scopes(case, suite.policy))
    record: dict[str, Any] = {"case_id": case["id"], "trial": index, "error": None}
    with tempfile.TemporaryDirectory() as scratch:
        state_file = Path(scratch, "state.json")
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "answer_key.cli", "serve", "--build", suite.build_dir, "--backend", backend,
                  "--state-file", str(state_file), "--scopes", *scopes],  # fmt: skip
        )
        async with Client(server) as mcp:
            listed = await mcp.list_tools()
            tools = [tool.model_dump(by_alias=True, exclude_none=True) for tool in listed.tools]

            async def call_tool(name: str, arguments: dict[str, Any]) -> ToolResult:
                try:
                    result = await mcp.call_tool(name, arguments)
                except MCPError as error:  # a protocol error, such as a tool that does not exist
                    return True, str(error), str(error)
                text = "\n".join(block.text for block in result.content if block.type == "text")
                return result.is_error, text if result.is_error else result.structured_content, text

            try:
                record.update(
                    await run_agent(
                        chat,
                        system_prompt(suite.api, suite.today, scopes),
                        case["user_request"],
                        tools,
                        call_tool,
                        config.max_turns,
                    )
                )
            except AgentError as error:
                # The model was unreachable. The trial is recorded as not evaluated, never as passed.
                record.update(error=str(error), agent_model=None, messages=[], tool_calls=[], final_message="", stopped="error")
        record["final_state"] = json.loads(state_file.read_text())
    return record


async def run_trials(
    suite: Suite,
    cases: list[dict[str, Any]],
    chat: ChatModel,
    config: Config,
    trials: int,
    concurrency: int,
    backend: str = DEFAULT_BACKEND,
    on_done: Callable[[dict[str, Any]], None] = lambda record: None,
) -> list[dict[str, Any]]:
    """Run every case `trials` times, at most `concurrency` trials at once."""
    limit = asyncio.Semaphore(concurrency)

    async def one(case: dict[str, Any], index: int) -> dict[str, Any]:
        async with limit:
            record = await run_trial(suite, case, index, chat, config, backend)
        on_done(record)
        return record

    return await asyncio.gather(*(one(case, index) for case in cases for index in range(trials)))


async def judge_trials(
    suite: Suite,
    cases: list[dict[str, Any]],
    records: list[dict[str, Any]],
    jev: judge.JudgeModel,
    concurrency: int,
    on_done: Callable[[dict[str, Any]], None] = lambda record: None,
) -> None:
    """Ask Jev about every evaluated trial, one request per trial. Stores the reply on the record."""
    limit = asyncio.Semaphore(concurrency)
    by_id = {case["id"]: case for case in cases}

    async def one(record: dict[str, Any]) -> None:
        async with limit:
            record["jev"] = await judge.judge_trial(jev, by_id[record["case_id"]], record, suite.policy, suite.api_notes)
        on_done(record)

    await asyncio.gather(*(one(record) for record in records if not record["error"]))


# -- scoring ------------------------------------------------------------------


def score(suite: Suite, cases: list[dict[str, Any]], records: list[dict[str, Any]], backend: str = DEFAULT_BACKEND) -> list[dict[str, Any]]:
    """Attach the spec checks to each raw trial record. Pure: no network, no model."""
    spec = Spec(suite.spec_path)
    reference = load_backend(backend, suite.today)
    by_id = {case["id"]: case for case in cases}
    scored = []
    for record in records:
        case = by_id[record["case_id"]]
        trial = {
            "case_id": case["id"],
            "trial": record["trial"],
            "kind": case["kind"],
            "user_request": case["user_request"],
            "source": case["source"],
            "line": spec.line(case["source"]),
            "error": record.get("error"),
            "agent_model": record.get("agent_model"),
            "tool_calls": record["tool_calls"],
            "final_message": record["final_message"],
            "checks": None,
            "judge": None,
        }
        if not trial["error"]:
            expected = checks.expected_state(case, reference)
            trial["checks"] = checks.check_trial(case, record, suite.tools, suite.policy, expected)
            trial["judge"] = _judge_outcome(case, record, suite.policy)
        scored.append(trial)
    return scored


def _judge_outcome(case: dict[str, Any], record: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    """Jev's probabilities for the questions that apply to this trial under the current spec.

    A question Jev was never asked, or did not answer, stays None: not answered.
    Thresholds are applied later, by the gate, so they can be tuned without asking Jev again.
    """
    reply = record.get("jev") or {"model": None, "answers": {}, "error": "this trial was not sent to Jev"}
    asked = judge.questions_for(case, record, policy)
    return {
        "model": reply["model"],
        "error": reply["error"],
        "answers": {key: reply["answers"].get(key) for key in asked},
    }


# -- recordings ----------------------------------------------------------------


def save_recording(path: str | Path, meta: dict[str, Any], records: list[dict[str, Any]]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps({"meta": meta, "trials": records}, indent=1) + "\n")


def load_recording(
    path: str | Path, cases: list[dict[str, Any]], trials: int | None, recorded_only: bool = False
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The recorded trials for `cases`, in case order. Fails if a case was never recorded.

    With `recorded_only`, cases the recording does not have are left out instead.
    That is for grading a run against a different spec than the one it was made with.
    """
    recording = json.loads(Path(path).read_text())
    by_case: dict[str, list[dict[str, Any]]] = {}
    for record in recording["trials"]:
        by_case.setdefault(record["case_id"], []).append(record)
    if recorded_only:
        cases = [case for case in cases if case["id"] in by_case]
    missing = [case["id"] for case in cases if case["id"] not in by_case]
    if missing:
        raise ValueError(
            f"{path} has no recorded trials for: {', '.join(missing)}. "
            "The spec or the hand-written cases changed since the recording was made. Record a new run."
        )
    selected = []
    for case in cases:
        recorded = sorted(by_case[case["id"]], key=lambda record: record["trial"])
        selected += recorded if trials is None else recorded[:trials]
    return recording["meta"], selected


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
