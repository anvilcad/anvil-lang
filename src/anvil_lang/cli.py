"""Command-line interface for anvil-lang.

One command: `anvil-lang check STUDY.json` lints a study offline. Findings are the
real output and go to stdout (one per line, or a JSON list with --json); the
summary and errors about the command itself go to stderr.
Exit codes: 0 no errors in the study, 1 the study has errors (or could not be
read), 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import NoReturn

from . import __version__
from .lint import LintError, lint


class _UsageError(Exception):
    pass


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(prog="anvil-lang", description="Lint anvil study-language files offline.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_ArgumentParser)
    c = sub.add_parser("check", help="units, dimensions and unresolved symbols of a study, without the engine")
    c.add_argument("study", help="a study JSON file (as stored in <project>.studies/)")
    c.add_argument("--json", action="store_true", help="print the findings as one JSON list")
    c.add_argument("-v", "--verbose", action="store_true", help="also print info findings")
    c.add_argument("-q", "--quiet", action="store_true", help="suppress the summary line")
    c.add_argument("--project", metavar="PROJECT.anvil.json",
                   help="the project file, so project parameters resolve (otherwise undeclared names warn)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except _UsageError as exc:
        print(f"anvil-lang: error: {exc}", file=sys.stderr)
        return 2
    try:
        with open(args.study, encoding="utf-8") as fh:
            study = json.load(fh)
        project = None
        if args.project:
            with open(args.project, encoding="utf-8") as fh:
                project = json.load(fh)
        findings = lint(study, project)
    except (OSError, ValueError, LintError) as exc:
        print(f"anvil-lang: error: {exc}", file=sys.stderr)
        return 1
    shown = [f for f in findings if args.verbose or args.json or f.level != "info"]
    if args.json:
        print(json.dumps([f.as_dict() for f in shown], indent=1))
    else:
        for f in shown:
            print(f"{f.level}: {f.where}: {f.message}")
    errors = sum(f.level == "error" for f in findings)
    if not args.quiet:
        infos = sum(f.level == "info" for f in findings)
        print(f"anvil-lang: {errors} error(s), {infos} left to the engine", file=sys.stderr)
    return 1 if errors else 0
