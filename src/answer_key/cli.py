"""Command line entry point: `answer-key <command>`. One command per pipeline stage."""

from __future__ import annotations

import argparse
import sys

from answer_key.spec import Spec, SpecError


def cmd_generate(args: argparse.Namespace) -> int:
    from answer_key import generate

    artifacts = generate.generate(Spec(args.spec), expose_deprecated=args.deprecated == "expose")
    paths = generate.write(artifacts, args.out)
    tools, cases, policy = artifacts["tools"]["tools"], artifacts["cases"]["cases"], artifacts["policy"]
    print(f"Generated from {args.spec}")
    print(f"  {len(tools):>2} tools          (deprecated operations {artifacts['tools']['deprecated']})")
    print(f"  {len(cases):>2} golden cases   (today is {artifacts['cases']['today']})")
    print(f"  safety policy:   destructive {sorted(policy['destructive']) or 'none'}, "
          f"deprecated {sorted(policy['deprecated']) or 'none'}")
    print("  wrote " + ", ".join(str(path) for path in paths))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from answer_key import server

    server.serve(args.build, args.scopes, args.state_file, args.backend)
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    import asyncio

    from answer_key import evaluate
    from answer_key.settings import load_config

    results = asyncio.run(
        evaluate.evaluate(
            args.build,
            args.handwritten,
            load_config(args.config),
            replay=args.replay,
            recorded_only=args.recorded_only,
            record=args.record,
            patterns=args.cases,
            trials=args.trials,
            concurrency=args.concurrency,
            backend=args.backend,
        )
    )
    evaluate.write_results(results, args.out)
    meta = results["meta"]
    errors = sum(1 for trial in results["trials"] if trial["error"])
    print(f"Evaluated {meta['cases']} cases, {meta['trials']} trials ({meta['mode']}) -> {args.out}")
    if errors:
        print(f"  {errors} trials could not be evaluated. The gate will fail.")
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    import json
    import os
    from pathlib import Path

    from answer_key import gate, scorecard
    from answer_key.settings import load_config

    results = json.loads(Path(args.results).read_text())
    baseline = json.loads(Path(args.baseline).read_text()) if args.baseline and Path(args.baseline).exists() else None
    report = gate.evaluate_gate(results, load_config(args.config), baseline)
    if args.scorecard:
        Path(args.scorecard).parent.mkdir(parents=True, exist_ok=True)
        Path(args.scorecard).write_text(scorecard.markdown(report, args.scorecard))
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    print(scorecard.terminal(report, args.scorecard, color))
    return 0 if report["passed"] else 1


def cmd_calibrate(args: argparse.Namespace) -> int:
    import asyncio

    import httpx

    from answer_key import calibrate, runner
    from answer_key.jev import Jev
    from answer_key.settings import load_config, load_credentials

    config = load_config(args.config)
    items = calibrate.load_labels(args.labels)
    if args.replay:
        replies = calibrate.load(args.replay)
    else:
        credentials = load_credentials()

        async def ask() -> dict:
            async with httpx.AsyncClient() as http:
                return await calibrate.ask_jev(items, Jev(credentials.api_key, credentials.jev_model, http))

        replies = asyncio.run(ask())
        if args.record:
            calibrate.save(args.record, {"recorded_at": runner.now(), "jev_model_requested": credentials.jev_model}, replies)
    print(calibrate.render(calibrate.report(items, replies, config)))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from answer_key import doctor

    return doctor.run()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="answer-key", description="OpenAPI as the answer key for MCP tool calling.")
    commands = parser.add_subparsers(dest="command", required=True)

    generate = commands.add_parser("generate", help="Emit MCP tools, golden eval cases and the safety policy from a spec.")
    generate.add_argument("--spec", required=True, help="Path to the OpenAPI document.")
    generate.add_argument("--out", required=True, help="Directory to write tools.json, cases.json and policy.json into.")
    generate.add_argument(
        "--deprecated",
        choices=["exclude", "expose"],
        default="exclude",
        help="Leave deprecated operations out of the tool list (default), or expose them with a deprecation notice.",
    )
    generate.set_defaults(run=cmd_generate)

    serve = commands.add_parser("serve", help="Serve the generated tools as an MCP server over stdio.")
    serve.add_argument("--build", required=True, help="Directory holding tools.json and policy.json.")
    serve.add_argument("--scopes", nargs="*", default=None, help="OAuth scopes granted to the caller. Default: all of them.")
    serve.add_argument("--state-file", help="Write the backend state to this file as JSON after every call.")
    serve.add_argument("--backend", default="answer_key.backend:Backend", help="Backend class, as module:ClassName.")
    serve.set_defaults(run=cmd_serve)

    evaluate = commands.add_parser("eval", help="Run the agent on every case (or replay a recording) and apply the spec checks.")
    evaluate.add_argument("--build", required=True, help="Directory holding the generated artifacts.")
    evaluate.add_argument("--out", required=True, help="Where to write results.json.")
    evaluate.add_argument("--handwritten", default="evals/handwritten.yaml", help="Hand-written cases to add to the generated ones.")
    evaluate.add_argument("--config", default="evals/config.yaml", help="Eval settings.")
    mode = evaluate.add_mutually_exclusive_group()
    mode.add_argument("--replay", metavar="FILE", help="Score this recording instead of calling the model. No network.")
    mode.add_argument("--record", metavar="FILE", help="Run live and save the raw trials to this file.")
    evaluate.add_argument(
        "--recorded-only",
        action="store_true",
        help="With --replay: skip cases the recording does not have. For grading a run against another spec.",
    )
    evaluate.add_argument("--cases", nargs="+", metavar="TEXT", help="Only run cases whose id contains one of these.")
    evaluate.add_argument("--trials", type=int, help="Trials per case. Default: the config's value.")
    evaluate.add_argument("--concurrency", type=int, help="Trials running at once. Default: the config's value.")
    evaluate.add_argument("--backend", default="answer_key.backend:Backend", help="Backend class, as module:ClassName.")
    evaluate.set_defaults(run=cmd_eval)

    gate = commands.add_parser("gate", help="Apply the thresholds to a results file. Exits 1 when the gate fails.")
    gate.add_argument("--results", required=True, help="results.json written by `eval`.")
    gate.add_argument("--scorecard", help="Where to write the Markdown scorecard.")
    gate.add_argument("--config", default="evals/config.yaml", help="Thresholds.")
    gate.add_argument("--baseline", metavar="FILE", help="Another results.json to compare the signals with. Ignored if missing.")
    gate.set_defaults(run=cmd_gate)

    calibrate = commands.add_parser("calibrate", help="Report how often Jev agrees with hand-labelled trials.")
    calibrate.add_argument("--labels", default="evals/calibration.yaml", help="The hand-labelled trials.")
    calibrate.add_argument("--config", default="evals/config.yaml", help="The judge thresholds to measure against.")
    source = calibrate.add_mutually_exclusive_group()
    source.add_argument("--replay", metavar="FILE", help="Use recorded Jev answers instead of asking. No network.")
    source.add_argument("--record", metavar="FILE", help="Ask Jev and save its answers to this file.")
    calibrate.set_defaults(run=cmd_calibrate)

    doctor = commands.add_parser("doctor", help="Check the toolchain, the environment and the network, and say whether to run live or replay.")
    doctor.set_defaults(run=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from answer_key.cases import CaseError
    from answer_key.settings import MissingCredential

    try:
        return args.run(args)
    except (SpecError, CaseError, MissingCredential, ValueError, FileNotFoundError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
