"""readme-runs command line."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from . import __version__, junit
from .parser import Block, Document, parse
from .runner import DEFAULT_IMAGE, ENGINES, ContainerRunner, LocalRunner, RunnerError, find_engine

TAIL_LINES = 40


def _tail(text: str, lines: int = TAIL_LINES) -> str:
    rows = text.rstrip("\n").splitlines()
    cut = rows[-lines:]
    prefix = [f"... ({len(rows) - lines} earlier lines hidden)"] if len(rows) > lines else []
    return "\n".join("    " + r for r in prefix + cut)


def _missing_command(output: str) -> str | None:
    match = re.search(r"(?:^|\s)([\w.+-]+): (?:command )?not found", output)
    return match.group(1) if match else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="readme-runs",
        description="Run the shell commands in a README, in order, to check that the setup steps still work.",
        epilog=(
            "Examples:\n"
            "  readme-runs\n"
            "  readme-runs docs/INSTALL.md --image python:3.12\n"
            "  readme-runs README.md docs/*.md\n"
            "  readme-runs --from 4\n"
            "  readme-runs --list"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "files", nargs="*", metavar="FILE", help="Markdown files, each run on its own (default: README.md)"
    )
    parser.add_argument("--image", help=f"container image to run in (default: {DEFAULT_IMAGE})")
    parser.add_argument(
        "--engine", choices=ENGINES, help="container engine (default: docker if installed, else podman)"
    )
    parser.add_argument(
        "--local", action="store_true", help="run on this machine in a temp copy, without a container"
    )
    parser.add_argument("--no-network", action="store_true", help="run the container without network access")
    parser.add_argument(
        "--timeout", type=float, default=300, metavar="SEC", help="per-block limit (default: 300)"
    )
    parser.add_argument(
        "--from",
        dest="start",
        type=int,
        default=1,
        metavar="N",
        help="report from block N on; earlier blocks still run, quietly, for setup",
    )
    parser.add_argument(
        "--check-output",
        action="store_true",
        help="check every console block's output lines, not just ones marked check-output",
    )
    parser.add_argument("--junit", metavar="FILE", help="also write a JUnit XML report to FILE")
    parser.add_argument("--list", action="store_true", help="show the blocks that would run, then exit")
    parser.add_argument("-v", "--verbose", action="store_true", help="print every block's output")
    parser.add_argument("--version", action="version", version=f"readme-runs {__version__}")
    return parser


def _checks_output(block: Block, args: argparse.Namespace) -> bool:
    return bool(block.output) and (block.check_output or args.check_output)


def _print_list(
    blocks: list[Block], skipped: list[int], env: dict[str, str], name: str, args: argparse.Namespace
) -> None:
    if env:
        print(f"  env: {', '.join(env)}")
    for block in blocks:
        notes = ["expected to fail"] if block.expect_fail else []
        if _checks_output(block, args):
            notes.append("output checked")
        note = f"  ({', '.join(notes)})" if notes else ""
        print(f"  {block.index:>2}. line {block.line:<5} {block.summary}{note}")
    if skipped:
        print(f"  skipped: line {', '.join(map(str, skipped))}")
    print(f"{len(blocks)} block(s) would run from {name}.")


def _run_file(
    path: Path, name: str, doc: Document, args: argparse.Namespace, results: list[junit.Result]
) -> int:
    checked = len(doc.blocks) - args.start + 1
    image = args.image or doc.image or DEFAULT_IMAGE
    source = path.resolve().parent
    if args.local:
        runner = LocalRunner(source, doc.env)
        where = "locally (not isolated)"
    else:
        engine = find_engine(args.engine)
        runner = ContainerRunner(source, image, network=not args.no_network, env=doc.env, engine=engine)
        where = f"in {image}"
    if args.start > 1:
        print(f"Running {checked} block(s) from {name} {where}, after {args.start - 1} setup block(s)\n")
    else:
        print(f"Running {len(doc.blocks)} block(s) from {name} {where}\n")

    try:
        runner.start()
        for block in doc.blocks:
            setup = block.index < args.start
            outcome = runner.run(block.script, args.timeout)
            if block.expect_fail:
                passed = outcome.code != 0 and not outcome.timed_out
            else:
                passed = outcome.code == 0
            missing = block.missing_output(outcome.output) if passed and _checks_output(block, args) else None
            if outcome.timed_out:
                reason = f"timed out after {args.timeout:g}s"
            elif missing is not None:
                passed = False
                reason = f"output has no line matching {missing!r}"
            elif passed:
                reason = None
            elif outcome.code == 0:
                reason = "expected it to fail, but it exited 0"
            else:
                reason = f"exit code {outcome.code}"
            if not setup or not passed:
                results.append((block, outcome, reason))
                status = "ok" if passed else "FAIL"
                where = f"{block.index:>2}. line {block.line:<5}"
                note = ", failed as expected" if passed and block.expect_fail else ""
                print(f"  {status:<4}  {where} {block.summary}  ({outcome.seconds:.1f}s{note})")
            if args.verbose and outcome.output.strip() and not setup:
                print(_tail(outcome.output, 10_000))
            if not passed:
                if setup:
                    print(f"\nSetup block {block.index} ran before --from {args.start} and failed.")
                print(f"\nBlock {block.index} (line {block.line}) failed: {reason}")
                if outcome.output.strip() and not args.verbose:
                    print(_tail(outcome.output))
                missing = _missing_command(outcome.output) if outcome.code else None
                if missing and not args.local:
                    print(
                        f"\nHint: '{missing}' isn't installed in {image}. Use an image that has it "
                        "(--image, or <!-- readme-runs: image=IMAGE --> in the README), "
                        "or install it in an earlier README step."
                    )
                later = doc.blocks[max(block.index, args.start - 1) :]
                results.extend((rest, None, None) for rest in later)
                return 1
    finally:
        runner.stop()

    print(f"\nAll {checked} block(s) passed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = [Path(f) for f in args.files or ["README.md"]]
    if args.start != 1 and len(paths) > 1:
        print("readme-runs: --from works with one file at a time", file=sys.stderr)
        return 2

    docs: list[tuple[Path, Document]] = []
    for path in paths:
        try:
            docs.append((path, parse(path.read_text(encoding="utf-8"))))
        except FileNotFoundError:
            print(f"readme-runs: {path} not found", file=sys.stderr)
            return 2

    # Two files can share a name (docs/README.md and README.md), so use the full path once there are several.
    def suite_name(path: Path) -> str:
        return path.name if len(paths) == 1 else str(path)

    if args.list:
        for n, (path, doc) in enumerate(docs):
            if len(docs) > 1:
                if n:
                    print()
                print(path)
            _print_list(doc.blocks, doc.skipped, doc.env, path.name, args)
        return 0

    suites: list[tuple[str, list[junit.Result]]] = []
    failed: list[Path] = []
    code = 0
    try:
        for n, (path, doc) in enumerate(docs):
            if n:
                print()
            if not doc.blocks:
                print(f"No bash, sh or console code blocks found in {path}.")
                continue
            if not 1 <= args.start <= len(doc.blocks):
                print(
                    f"readme-runs: --from {args.start} is out of range; "
                    f"{path.name} has blocks 1-{len(doc.blocks)}",
                    file=sys.stderr,
                )
                return 2
            results: list[junit.Result] = []
            suites.append((suite_name(path), results))
            if _run_file(path, suite_name(path), doc, args, results):
                failed.append(path)
                code = 1
    except RunnerError as exc:
        print(f"readme-runs: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130

    if len(docs) > 1:
        print(f"\n{len(docs) - len(failed)} of {len(docs)} file(s) passed.")
        if failed:
            print(f"Failed: {', '.join(map(str, failed))}")
    if args.junit:
        try:
            junit.write(Path(args.junit), suites)
        except OSError as exc:
            print(f"readme-runs: couldn't write {args.junit}: {exc.strerror}", file=sys.stderr)
            return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
