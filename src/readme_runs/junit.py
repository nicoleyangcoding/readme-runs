"""JUnit XML report, the format most CI dashboards and test reporters read."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from .parser import Block
from .runner import Outcome

# (block, outcome or None if it never ran, failure reason or None if it passed)
Result = tuple[Block, Optional[Outcome], Optional[str]]

# XML 1.0 can't hold most control characters, and command output is full of them (colors, progress bars).
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _clean(text: str) -> str:
    return _INVALID.sub("", _ANSI.sub("", text))


def _counts(results: list[Result]) -> dict[str, str]:
    seconds = sum(outcome.seconds for _, outcome, _ in results if outcome)
    return {
        "tests": str(len(results)),
        "failures": str(sum(1 for _, _, reason in results if reason)),
        "errors": "0",
        "skipped": str(sum(1 for _, outcome, _ in results if outcome is None)),
        "time": f"{seconds:.3f}",
    }


def write(path: Path, suites: list[tuple[str, list[Result]]]) -> None:
    root = ET.Element("testsuites", _counts([r for _, results in suites for r in results]))
    for suite, results in suites:
        group = ET.SubElement(root, "testsuite", {"name": suite, **_counts(results)})
        for block, outcome, reason in results:
            case = ET.SubElement(
                group,
                "testcase",
                classname=suite,
                name=_clean(f"{block.index}. line {block.line}: {block.summary}"),
                time=f"{outcome.seconds:.3f}" if outcome else "0",
            )
            if outcome is None:
                ET.SubElement(case, "skipped", message="not run because an earlier block failed")
                continue
            if reason:
                ET.SubElement(case, "failure", message=reason).text = _clean(outcome.output)
            elif outcome.output.strip():
                ET.SubElement(case, "system-out").text = _clean(outcome.output)
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
