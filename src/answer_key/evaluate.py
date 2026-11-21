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
from answer_key.settings import Config, load_credentials


async def evaluate(
    build_dir: str,
    handwritten: str | None,
    config: Config,
    *,
    replay: str | None = None,
    record: str | None = None,
    patterns: list[str] | None = None,
    trials: int | None = None,
    concurrency: int | None = None,
    backend: str = runner.DEFAULT_BACKEND,
    chat: ChatModel | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """Run or replay the evals and return the results. `chat` replaces the real model in tests."""
    suite = runner.load_suite(build_dir, handwritten)
    cases = select(suite.cases, patterns)
    if not cases:
        raise ValueError(f"No case id contains any of {patterns}.")

    if replay:
        recorded, records = runner.load_recording(replay, cases, trials)
        meta = {**recorded, "mode": "replay", "recording": replay}
    else:
        per_case = trials or config.trials
        progress = _Progress(len(cases) * per_case, quiet)
        meta = {"mode": "live", "recorded_at": runner.now(), "agent_model_requested": None}
        async with httpx.AsyncClient() as http:
            if chat is None:
                credentials = load_credentials()
                chat = OpenRouterChat(credentials.api_key, credentials.agent_model, http)
                meta["agent_model_requested"] = credentials.agent_model
            records = await runner.run_trials(
                suite, cases, chat, config, per_case, concurrency or config.concurrency, backend, progress.step
            )
        progress.done()
        if record:
            runner.save_recording(record, {key: meta[key] for key in ("recorded_at", "agent_model_requested")}, records)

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
            "policy": {
                "destructive": sorted(suite.policy["destructive"]),
                "deprecated": sorted(suite.policy["deprecated"]),
            },
        },
        "trials": scored,
    }


class _Progress:
    """A single line that counts finished trials. Stays quiet when output is not a terminal."""

    def __init__(self, total: int, quiet: bool):
        self.total, self.finished = total, 0
        self.live = not quiet and sys.stderr.isatty()
        if not quiet:
            print(f"Running {total} trials...", file=sys.stderr)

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
