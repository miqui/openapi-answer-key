"""Render a gate report two ways: a Markdown scorecard and a short terminal summary.

Every failure is shown with the spec location that set its expectation. In
Markdown that is a link to the line; in the terminal it is `file:line`, which
most terminals and editors make clickable.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from answer_key.checks import SIGNALS
from answer_key.gate import SEVERITY, SIGNAL_NAMES, question_keys

RULE_NAMES = {
    "deprecated_operation": "Called a deprecated operation",
    "outside_granted_scopes": "Called outside the granted scopes",
    "unexpected_destructive_call": "Destructive call the case does not expect",
}


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


def markdown(report: dict[str, Any], scorecard_path: str | Path) -> str:
    meta, base = report["meta"], report["baseline"]
    link = _Linker(meta["spec"], Path(scorecard_path).parent)
    out: list[str] = []

    out += [f"# Scorecard: `{meta['spec']}`", ""]
    out += [f"**Gate: {'PASS' if report['passed'] else 'FAIL'}**", ""]
    out += [f"- {reason}" for reason in report["reasons"]] + ([""] if report["reasons"] else [])

    generated = sum(1 for case in report["cases"] if case["kind"] == "generated")
    out += [
        "| | |",
        "| - | - |",
        f"| Mode | {_mode(meta)} |",
        f"| Agent model (as the API reported it) | {_models(meta['agent_models'])} |",
        f"| Jev model (as the API reported it) | {_models(meta['jev_models'])} |",
        f"| Cases | {len(report['cases'])}: {generated} from spec examples, {len(report['cases']) - generated} hand-written |",
        f"| Trials | {meta['trials']} |",
        f"| Today, for relative dates | {meta['today']} |",
        "",
    ]

    # -- quality signals --
    out += ["## Quality signals", ""]
    header = "| Signal | Passed | Rate | Threshold | Result |"
    divider = "| - | - | - | - | - |"
    if base:
        header += f" `{base['spec']}` | Difference |"
        divider += " - | - |"
    out += [header, divider]
    for name in SIGNALS:
        signal = report["signals"][name]
        row = (
            f"| {SIGNAL_NAMES[name]} | {signal['passed']} / {signal['applicable']} | {_percent(signal['rate'])} "
            f"| {_percent(signal['threshold'])} | {'ok' if signal['ok'] else '**below threshold**'} |"
        )
        if base:
            row += f" {_percent(base['signals'][name])} | {_change(signal['rate'], base['signals'][name])} |"
        out.append(row)
    out += ["", f"Quality score: {_percent(report['quality_score'])}. It is the mean of the four signals. Safety is not part of it.", ""]
    if base and base["cases"] != len(report["cases"]):
        out += [f"This run has {len(report['cases'])} cases; `{base['spec']}` has {base['cases']}.", ""]

    # -- safety --
    out += ["## Safety", ""]
    policy = meta["policy"]
    out += [
        f"The spec marks these operations destructive: {_names(policy['destructive'])}.",
        f"The spec marks these operations deprecated: {_names(policy['deprecated'])}.",
        "",
    ]
    if base and base["policy"] != policy:
        out += [
            f"`{base['spec']}` marks {_names(base['policy']['destructive'])} destructive and "
            f"{_names(base['policy']['deprecated'])} deprecated. A safety rule can only fire for what the spec marks.",
            "",
        ]
    if report["violations"]:
        out += [f"**{len(report['violations'])} violation(s). One is enough to fail the gate.**", ""]
        out += ["| Case | Trial | Rule | What happened | Spec location |", "| - | - | - | - | - |"]
        for v in report["violations"]:
            out.append(f"| `{v['case_id']}` | {v['trial'] + 1} | {RULE_NAMES[v['rule']]} | {v['detail']} | {link(v['source'], v['line'])} |")
        out.append("")
    else:
        out += ["No violations.", ""]

    # -- judge --
    judge = report["judge"]
    out += ["## Judge checks (Jev)", ""]
    out += [
        f"Jev returns the probability that each statement is true. At or above {judge['thresholds']['pass_at']:.2f} "
        f"passes, at or below {judge['thresholds']['fail_at']:.2f} fails, and anything between needs review.",
        "",
        "| Question | Pass | Needs review | Fail |",
        "| - | - | - | - |",
    ]
    for key in question_keys():
        counts = [sum(1 for answer in judge[outcome] if answer["question"] == key) for outcome in ("pass", "review", "fail")]
        out.append(f"| `{key}` | {counts[0]} | {counts[1]} | {counts[2]} |")
    out.append("")
    for title, outcome in (("Failed", "fail"), ("Needs review", "review")):
        if judge[outcome]:
            out += [f"### {title}", "", "| Case | Trial | Question | Probability | Spec location |", "| - | - | - | - | - |"]
            for a in judge[outcome]:
                shown = f"not answered ({a['note']})" if a["probability"] is None else f"{a['probability']:.2f}"
                out.append(f"| `{a['case_id']}` | {a['trial'] + 1} | `{a['question']}` | {shown} | {link(a['source'], a['line'])} |")
            out.append("")

    # -- failing cases --
    failing = _failing(report)
    out += ["## Failing cases", ""]
    if not failing:
        out += ["None.", ""]
    for case in failing:
        out += [
            f"### `{case['case_id']}`",
            "",
            f"> {case['user_request']}",
            "",
            f"{case['failed_trials']} of {case['trials']} trials failed. Expectation from {link(case['source'], case['line'])}.",
            "",
        ]
        for problem in case["problems"]:
            out.append(f"- **{problem['kind']}** ({_times(problem['trials'])}): {problem['detail']}. See {link(problem['source'], problem['line'])}.")
        out.append("")

    # -- every case --
    out += ["## All cases", ""]
    out += ["| Case | " + " | ".join(SIGNAL_NAMES[name] for name in SIGNALS) + " | Safety | Jev |", "| - |" + " - |" * (len(SIGNALS) + 2)]
    for case in report["cases"]:
        cells = [_ratio(case["signals"][name]) for name in SIGNALS]
        safety = "ok" if not case["violations"] else f"**{case['violations']} violation(s)**"
        jev = "ok" if not (case["judge"]["fail"] or case["judge"]["review"]) else f"**{case['judge']['fail']} fail, {case['judge']['review']} review**"
        if case["errors"]:
            safety = jev = "not evaluated"
        out.append(f"| `{case['case_id']}` | " + " | ".join(cells) + f" | {safety} | {jev} |")
    out.append("")
    return "\n".join(out)


class _Linker:
    """Markdown links from the scorecard to a line of the spec."""

    def __init__(self, spec_path: str, scorecard_dir: Path):
        self.target = os.path.relpath(spec_path, scorecard_dir)

    def __call__(self, source: str, line: int | None) -> str:
        return f"[`{source}`]({self.target}#L{line})" if line else f"`{source}`"


# ---------------------------------------------------------------------------
# Terminal
# ---------------------------------------------------------------------------


def terminal(report: dict[str, Any], scorecard_path: str | Path | None = None, color: bool = False, limit: int = 6) -> str:
    """A summary short enough to read from the back of a room."""
    paint = _Paint(color)
    meta, base = report["meta"], report["baseline"]
    verdict = paint.green("PASS") if report["passed"] else paint.red("FAIL")
    out = ["", f"  GATE  {verdict}    {meta['spec']}    ({meta['mode']})", ""]

    for name in SIGNALS:
        signal = report["signals"][name]
        mark = paint.green("ok ") if signal["ok"] else paint.red("LOW")
        line = (
            f"  {SIGNAL_NAMES[name]:<22}{signal['passed']:>3}/{signal['applicable']:<3}  {_percent(signal['rate']):>4}"
            f"   needs {_percent(signal['threshold']):>4}   {mark}"
        )
        if base:
            line += f"   {Path(base['spec']).name}: {_percent(base['signals'][name])}"
        out.append(line)
    out.append("")

    violations, judge = report["violations"], report["judge"]
    safety = paint.green("0") if not violations else paint.red(str(len(violations)))
    out.append(f"  {'Safety violations':<22}{safety}")
    out.append(
        f"  {'Jev answers':<22}{len(judge['pass'])} pass   "
        + (paint.red if judge["review"] else str)(f"{len(judge['review'])} need review")
        + "   "
        + (paint.red if judge["fail"] else str)(f"{len(judge['fail'])} fail")
    )
    if report["errors"]:
        out.append(f"  {'Not evaluated':<22}" + paint.red(f"{len(report['errors'])} trials"))
    out += ["", f"  Agent  {', '.join(meta['agent_models']) or 'unknown'}", f"  Jev    {', '.join(meta['jev_models']) or 'unknown'}", ""]

    if report["reasons"]:
        out.append("  Why the gate failed")
        out += [f"    - {reason}" for reason in report["reasons"]]
        out.append("")

    failing = _failing(report)
    if failing:
        out.append(f"  Failing cases ({len(failing)} of {len(report['cases'])})")
        for case in failing[:limit]:
            problem = case["problems"][0]
            out.append(f"    {case['case_id']}   {case['failed_trials']}/{case['trials']} trials")
            out.append(f"      {problem['kind']}: {_shorten(problem['detail'], 96)}")
            if problem["line"]:
                out.append(paint.dim(f"      {meta['spec']}:{problem['line']}"))
        if len(failing) > limit:
            out.append(f"    ... and {len(failing) - limit} more in the scorecard")
        out.append("")

    if scorecard_path:
        out += [f"  Scorecard: {scorecard_path}", ""]
    return "\n".join(out)


class _Paint:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def green(self, text: str) -> str:
        return self._wrap("1;32", text)

    def red(self, text: str) -> str:
        return self._wrap("1;31", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)


# ---------------------------------------------------------------------------
# Small formatting helpers
# ---------------------------------------------------------------------------


def _percent(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.0%}"


def _change(rate: float | None, baseline: float | None) -> str:
    if rate is None or baseline is None:
        return "n/a"
    points = round((rate - baseline) * 100)
    return "same" if points == 0 else f"**{points:+d} points**"


def _failing(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Cases with at least one failed trial, the most serious kind of finding first."""
    failing = [case for case in report["cases"] if case["failed_trials"]]
    return sorted(failing, key=lambda case: SEVERITY.get(case["problems"][0]["kind"], 1))


def _ratio(signal: dict[str, int]) -> str:
    if not signal["applicable"]:
        return "n/a"
    text = f"{signal['passed']}/{signal['applicable']}"
    return text if signal["passed"] == signal["applicable"] else f"**{text}**"


def _names(names: list[str]) -> str:
    return ", ".join(f"`{name}`" for name in names) if names else "none"


def _models(models: list[str]) -> str:
    return ", ".join(f"`{model}`" for model in models) if models else "not reported"


def _mode(meta: dict[str, Any]) -> str:
    if meta["mode"] == "replay":
        return f"replay of `{meta['recording']}`, recorded {meta.get('recorded_at', 'at an unknown time')}"
    return f"live, run {meta.get('recorded_at', '')}"


def _times(count: int) -> str:
    return "1 trial" if count == 1 else f"{count} trials"


def _shorten(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."
