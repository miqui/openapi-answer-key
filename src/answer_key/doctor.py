"""`answer-key doctor`: is this machine ready, and should the demo run live or from recordings?

It checks the toolchain (Python, uv, Node.js, OpenLint), the environment
variables, and whether OpenRouter is reachable. It prints whether a variable is
set and never prints a secret's value.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

from answer_key.settings import DEFAULT_JEV_MODEL

# Both lists are public and need no key.
CHAT_MODELS_URL = "https://openrouter.ai/api/v1/models"
DECISION_MODELS_URL = "https://openrouter.ai/api/v1/models?output_modalities=decisions"
RECORDINGS = ("recordings/good/run.json", "recordings/weak/run.json")
OK, WARN, BAD = "ok", "warn", "FAIL"


def run() -> int:
    """Print the checks and a recommendation. Returns the exit code."""
    load_dotenv()
    lines: list[tuple[str, str, str]] = []

    def check(status: str, name: str, detail: str) -> bool:
        lines.append((status, name, detail))
        return status == OK

    # -- toolchain: without these nothing runs ------------------------------
    python_ok = sys.version_info >= (3, 12)
    toolchain = [check(OK if python_ok else BAD, "Python", f"{sys.version.split()[0]}" + ("" if python_ok else ", need 3.12 or newer"))]

    uv = _version(["uv", "--version"])
    toolchain.append(check(OK if uv else BAD, "uv", uv or "not found. Install it: brew install uv"))

    node = _version(["node", "--version"])
    if not node:
        toolchain.append(check(BAD, "Node.js", "not found. Install it: brew install node@24"))
    else:
        major = int(re.match(r"v?(\d+)", node)[1])
        fits = major == 22 or major >= 24  # OpenLint's engines: ^22.0 || >=24.0
        toolchain.append(check(OK if fits else BAD, "Node.js", node + ("" if fits else ", OpenLint needs 22 or 24 and newer")))

    pinned = json.loads(Path("package.json").read_text())["devDependencies"]["openlint"]
    openlint = _version(["node_modules/.bin/openlint", "--version"])
    if not openlint:
        toolchain.append(check(BAD, "OpenLint", f"not installed. Run: npm ci   (installs the pinned {pinned})"))
    else:
        match = openlint == pinned
        toolchain.append(check(OK if match else BAD, "OpenLint", openlint + ("" if match else f", but package.json pins {pinned}. Run: npm ci")))

    # -- live mode: key, model, network --------------------------------------
    key = bool(os.environ.get("OPENROUTER_API_KEY", "").strip())
    agent = os.environ.get("AGENT_MODEL", "").strip()
    jev = os.environ.get("JEV_MODEL", "").strip() or DEFAULT_JEV_MODEL
    reachable, chat_models, decision_models = _openrouter()
    live = [check(OK if key else WARN, "OPENROUTER_API_KEY", "set" if key else "not set. Live mode needs it in .env")]

    # The agent under test must be a chat model that can call tools. Jev, for one, is not.
    if not agent:
        live.append(check(WARN, "AGENT_MODEL", "not set. Live mode needs the agent's model slug in .env"))
    elif not reachable:
        live.append(check(OK, "AGENT_MODEL", f"{agent} (not verified: OpenRouter is unreachable)"))
    elif agent in decision_models:
        live.append(check(WARN, "AGENT_MODEL", f"{agent} is a decision model. The agent must be a chat model with tool calling"))
    elif agent not in chat_models:
        live.append(check(WARN, "AGENT_MODEL", f"{agent} is not a model OpenRouter lists"))
    elif not chat_models[agent]:
        live.append(check(WARN, "AGENT_MODEL", f"{agent} does not support tool calling"))
    else:
        live.append(check(OK, "AGENT_MODEL", f"{agent} (chat model with tool calling)"))

    jev_listed = not reachable or jev in decision_models
    suffix = "" if os.environ.get("JEV_MODEL", "").strip() else " (default)"
    if jev_listed:
        check(OK, "JEV_MODEL", jev + suffix)
    else:
        live.append(check(WARN, "JEV_MODEL", f"{jev} is not in OpenRouter's list of decision models"))
    live.append(check(OK if reachable else WARN, "OpenRouter", "reachable" if reachable else "not reachable from this network"))

    # -- replay mode: the committed recordings ----------------------------------
    missing = [path for path in RECORDINGS if not Path(path).exists()]
    replay = check(OK if not missing else WARN, "Recordings", "both present" if not missing else "missing: " + ", ".join(missing))

    width = max(len(name) for _, name, _ in lines)
    print()
    for status, name, detail in lines:
        print(f"  {status:<4}  {name:<{width}}  {detail}")
    print()

    if not all(toolchain):
        print("  Not ready. Fix the FAIL lines above, then run `make doctor` again.\n")
        return 1
    if all(live):
        print("  Ready for a LIVE run:   make demo-good   and   make demo-weak")
        print("  " + ("The recordings are there too:   make replay" if replay else "No recordings yet. `make record` creates them.") + "\n")
        return 0
    if replay:
        print("  Live mode is not available (see the warn lines). Use REPLAY mode:   make replay\n")
        return 0
    print("  Neither mode is available: live needs the warn lines fixed, and replay needs the recordings.\n")
    return 1


def _version(command: list[str]) -> str | None:
    """The tool's version string, or None when it is not installed."""
    if not (shutil.which(command[0]) or Path(command[0]).exists()):
        return None
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip().splitlines()[0] if result.returncode == 0 and result.stdout.strip() else None


def _openrouter() -> tuple[bool, dict[str, bool], set[str]]:
    """(reachable, chat model id -> supports tool calling, decision model ids). Sends no credentials."""
    try:
        chat = httpx.get(CHAT_MODELS_URL, timeout=8)
        decisions = httpx.get(DECISION_MODELS_URL, timeout=8)
        chat.raise_for_status()
        decisions.raise_for_status()
        chat_models = {m["id"]: "tools" in (m.get("supported_parameters") or []) for m in chat.json()["data"]}
        decision_models = {m["id"] for m in decisions.json()["data"]}
    except (httpx.HTTPError, ValueError, KeyError):
        return False, {}, set()
    return True, chat_models, decision_models
