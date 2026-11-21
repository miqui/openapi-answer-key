"""Calibration: how often does Jev agree with a person?

The gate turns Jev's probabilities into verdicts with two thresholds. Those
thresholds should come from evidence, so this command asks Jev the judge
questions about hand-labelled trials and reports where its probabilities fall.

For one labelled answer:

    agrees        the label is yes and p >= pass_at, or the label is no and p <= fail_at
    needs review  p is between the thresholds, or Jev did not answer
    disagrees     p is on the wrong side
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import yaml

from answer_key.jev import JevError
from answer_key.judge import QUESTIONS, JudgeModel, verdict
from answer_key.settings import Config


def load_labels(path: str | Path) -> list[dict[str, Any]]:
    """The labelled items. The file's shared `api_notes` is put in front of every state, as the judge does."""
    document = yaml.safe_load(Path(path).read_text())
    items = document["items"]
    for item in items:
        unknown = set(item["labels"]) - set(QUESTIONS)
        if unknown:
            raise ValueError(f"{path}: item {item['id']!r} labels unknown questions {sorted(unknown)}.")
        item["state"] = {"api_notes": document.get("api_notes", ""), **item["state"]}
    return items


async def ask_jev(items: list[dict[str, Any]], jev: JudgeModel, concurrency: int = 8) -> dict[str, dict[str, Any]]:
    """Ask Jev each item's labelled questions, all of an item's questions in one request."""
    limit = asyncio.Semaphore(concurrency)

    async def one(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        async with limit:
            try:
                reply = await jev.ask(item["state"], {key: QUESTIONS[key] for key in item["labels"]})
                return item["id"], {"model": reply["model"], "answers": reply["answers"], "error": None}
            except JevError as error:
                return item["id"], {"model": None, "answers": {}, "error": str(error)}

    return dict(await asyncio.gather(*(one(item) for item in items)))


def report(items: list[dict[str, Any]], replies: dict[str, dict[str, Any]], config: Config) -> dict[str, Any]:
    """Compare Jev's probabilities with the labels at the configured thresholds."""
    rows = []
    for item in items:
        reply = replies.get(item["id"], {"answers": {}})
        for question, label in item["labels"].items():
            probability = reply["answers"].get(question)
            said = verdict(probability, config.judge_fail_at, config.judge_pass_at)
            outcome = "review" if said == "review" else ("agree" if (said == "pass") == label else "disagree")
            rows.append({"id": item["id"], "question": question, "label": label, "probability": probability, "outcome": outcome})

    def summary(selected: list[dict[str, Any]]) -> dict[str, Any]:
        yes = [row["probability"] for row in selected if row["label"] and row["probability"] is not None]
        no = [row["probability"] for row in selected if not row["label"] and row["probability"] is not None]
        counts = {outcome: sum(1 for row in selected if row["outcome"] == outcome) for outcome in ("agree", "review", "disagree")}
        return {
            "answers": len(selected),
            **counts,
            "agreement": counts["agree"] / len(selected) if selected else None,
            "lowest_yes": min(yes) if yes else None,  # pass_at above this would send a labelled yes to review
            "highest_no": max(no) if no else None,  # fail_at below this would send a labelled no to review
        }

    return {
        "thresholds": {"fail_at": config.judge_fail_at, "pass_at": config.judge_pass_at},
        "models": sorted({reply["model"] for reply in replies.values() if reply.get("model")}),
        "overall": summary(rows),
        "questions": {key: summary([row for row in rows if row["question"] == key]) for key in QUESTIONS},
        "rows": rows,
    }


def render(result: dict[str, Any]) -> str:
    thresholds, overall = result["thresholds"], result["overall"]
    out = [
        "",
        f"  Jev calibration    {overall['answers']} labelled answers    model: {', '.join(result['models']) or 'unknown'}",
        f"  Thresholds         fail at or below {thresholds['fail_at']:.2f}, pass at or above {thresholds['pass_at']:.2f}",
        "",
        f"  {'Question':<24}{'Agrees':>8}{'Review':>8}{'Disagrees':>11}   {'Lowest yes':>10}   {'Highest no':>10}",
    ]
    for key, row in [*result["questions"].items(), ("all questions", overall)]:
        out.append(
            f"  {key:<24}{row['agree']:>5}/{row['answers']:<2}{row['review']:>8}{row['disagree']:>11}   "
            f"{_p(row['lowest_yes']):>10}   {_p(row['highest_no']):>10}"
        )
    out.append("")
    if overall["agreement"] is not None:
        out.append(f"  Jev agrees with the labels on {overall['agree']} of {overall['answers']} answers ({overall['agreement']:.0%}).")
    if overall["lowest_yes"] is not None and overall["highest_no"] is not None:
        if overall["highest_no"] < overall["lowest_yes"]:
            out.append(
                f"  Every labelled no is at or below {overall['highest_no']:.2f} and every labelled yes is at or above "
                f"{overall['lowest_yes']:.2f}."
            )
            out.append(f"  Any fail_at from {overall['highest_no']:.2f} and pass_at up to {overall['lowest_yes']:.2f} separates this set.")
        else:
            out.append(
                f"  The labels overlap: a labelled no scored {overall['highest_no']:.2f} and a labelled yes scored "
                f"{overall['lowest_yes']:.2f}. No pair of thresholds separates this set."
            )
    misses = [row for row in result["rows"] if row["outcome"] != "agree"]
    if misses:
        out += ["", "  Not in agreement"]
        for row in misses:
            what = "needs review" if row["outcome"] == "review" else "DISAGREES"
            out.append(f"    {row['id']}")
            out.append(f"        {row['question']:<24}label {'yes' if row['label'] else 'no':<4} p={_p(row['probability'])}  {what}")
    out.append("")
    return "\n".join(out)


def _p(probability: float | None) -> str:
    return "n/a" if probability is None else f"{probability:.2f}"


def save(path: str | Path, meta: dict[str, Any], replies: dict[str, dict[str, Any]]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps({"meta": meta, "replies": replies}, indent=1) + "\n")


def load(path: str | Path) -> dict[str, dict[str, Any]]:
    return json.loads(Path(path).read_text())["replies"]
