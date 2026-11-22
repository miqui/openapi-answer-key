"""One eval run, live or replayed, from cases to a results file.

    live     the agent model is called through OpenRouter; needs OPENROUTER_API_KEY
    replay   recorded trials are scored again; needs no network and no key

Either way the spec checks are computed fresh from the current spec, so a
replay shows what today's spec says about yesterday's agent behaviour.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx

from answer_key import runner
from answer_key.agent import ChatModel, OpenRouterChat
from answer_key.cases import select
from answer_key.jev import Jev
from answer_key.judge import JudgeModel
from answer_key.settings import Config, load_credentials


async def evaluate(
    build_dir: str,
    handwritten: str | None,
    config: Config,
    *,
    replay: str | None = None,
    recorded_only: bool = False,
    record: str | None = None,
    patterns: list[str] | None = None,
    trials: int | None = None,
    concurrency: int | None = None,
    backend: str = runner.DEFAULT_BACKEND,
    chat: ChatModel | None = None,
    jev: JudgeModel | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """Run or replay the evals and return the results. `chat` and `jev` replace the real models in tests."""
    suite = runner.load_suite(build_dir, handwritten)
    cases = select(suite.cases, patterns)
    if not cases:
        raise ValueError(f"No case id contains any of {patterns}.")

    if replay:
        recorded, records = runner.load_recording(replay, cases, trials, recorded_only)
        recorded_ids = {record["case_id"] for record in records}
        cases = [case for case in cases if case["id"] in recorded_ids]
        meta = {**recorded, "mode": "replay", "recording": replay}
    else:
        per_case = trials or config.trials
        at_once = concurrency or config.concurrency
        meta = {"mode": "live", "recorded_at": runner.now(), "agent_model_requested": None, "jev_model_requested": None}
        async with httpx.AsyncClient() as http:
            if chat is None:  # the real thing: both models through OpenRouter, on one key
                credentials = load_credentials()
                chat = OpenRouterChat(credentials.api_key, credentials.agent_model, http)
                jev = Jev(credentials.api_key, credentials.jev_model, http)
                meta.update(agent_model_requested=credentials.agent_model, jev_model_requested=credentials.jev_model)

            progress = _Progress("Running", len(cases) * per_case, quiet)
            records = await runner.run_trials(suite, cases, chat, config, per_case, at_once, backend, progress.step)
            progress.done()

            if jev is not None:
                progress = _Progress("Asking Jev about", sum(1 for r in records if not r["error"]), quiet)
                await runner.judge_trials(suite, cases, records, jev, at_once, progress.step)
                progress.done()
        if record:
            runner.save_recording(record, meta, records)

    scored = runner.score(suite, cases, records, backend)
    return {
        "meta": {
            **meta,
            "spec": suite.spec_path,
            "build": suite.build_dir,
            "today": suite.today,
            "cases": len(cases),
            "trials": len(scored),
            # The model IDs the API reported, which can be more specific than the slug requested.
            "agent_models": sorted({trial["agent_model"] for trial in scored if trial["agent_model"]}),
            "jev_models": sorted({trial["judge"]["model"] for trial in scored if trial["judge"] and trial["judge"]["model"]}),
            "policy": {
                "destructive": sorted(suite.policy["destructive"]),
                "deprecated": sorted(suite.policy["deprecated"]),
            },
        },
        "trials": scored,
    }


class _Progress:
    """A single line that counts finished trials. Stays quiet when output is not a terminal."""

    def __init__(self, doing: str, total: int, quiet: bool):
        self.total, self.finished = total, 0
        self.live = not quiet and sys.stderr.isatty()
        if not quiet:
            print(f"{doing} {total} trials...", file=sys.stderr)

    def step(self, record: dict[str, Any]) -> None:
        self.finished += 1
        if self.live:
            print(f"\r  {self.finished}/{self.total} done", end="", file=sys.stderr, flush=True)

    def done(self) -> None:
        if self.live:
            print(file=sys.stderr)


def write_results(results: dict[str, Any], path: str | Path) -> None:
    import json

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(results, indent=1) + "\n")
