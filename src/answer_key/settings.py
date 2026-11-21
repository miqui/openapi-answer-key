"""Configuration: evals/config.yaml for the numbers, the environment for credentials."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

DEFAULT_JEV_MODEL = "typesafe/jev-1.14"


class MissingCredential(RuntimeError):
    """A required environment variable is not set. The message says which, and what to do."""


@dataclass(frozen=True)
class Config:
    trials: int = 3
    concurrency: int = 8
    max_turns: int = 6
    thresholds: dict[str, float] = field(default_factory=dict)
    judge_fail_at: float = 0.30
    judge_pass_at: float = 0.70


def load_config(path: str | Path = "evals/config.yaml") -> Config:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    judge = raw.get("judge", {})
    config = Config(
        trials=raw.get("trials", 3),
        concurrency=raw.get("concurrency", 8),
        max_turns=raw.get("max_turns", 6),
        thresholds=raw.get("thresholds", {}),
        judge_fail_at=judge.get("fail_at", 0.30),
        judge_pass_at=judge.get("pass_at", 0.70),
    )
    if not 0 <= config.judge_fail_at < config.judge_pass_at <= 1:
        raise ValueError(f"{path}: judge.fail_at must be below judge.pass_at, both between 0 and 1.")
    return config


@dataclass(frozen=True)
class Credentials:
    api_key: str
    agent_model: str
    jev_model: str

    def __repr__(self) -> str:  # never let the key reach a log or a traceback
        return f"Credentials(api_key=<hidden>, agent_model={self.agent_model!r}, jev_model={self.jev_model!r})"


def load_credentials() -> Credentials:
    """Read the environment, after loading a git-ignored .env if there is one."""
    load_dotenv()  # does nothing when .env is absent; never overrides variables already set
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise MissingCredential(
            "OPENROUTER_API_KEY is not set. Put it in .env (see .env.example) to run live, "
            "or run `make replay` to score the recorded runs with no network."
        )
    agent_model = os.environ.get("AGENT_MODEL", "").strip()
    if not agent_model:
        raise MissingCredential(
            "AGENT_MODEL is not set. Put the OpenRouter model slug of the agent under test in .env "
            "(see .env.example), or run `make replay`."
        )
    return Credentials(api_key, agent_model, os.environ.get("JEV_MODEL", "").strip() or DEFAULT_JEV_MODEL)
