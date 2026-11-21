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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except SpecError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
