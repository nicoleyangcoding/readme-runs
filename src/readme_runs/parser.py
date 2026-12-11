"""Find runnable shell blocks in a Markdown file."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

SCRIPT_LANGS = {"bash", "sh", "shell"}
SESSION_LANGS = {"console", "shell-session", "shellsession", "terminal"}

_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})\s*([^`\s]*)[^`]*$")
_DIRECTIVE = re.compile(r"<!--\s*readme-runs:\s*(.*?)\s*-->", re.IGNORECASE)
_PROMPT = re.compile(r"^\s*\$ ")
_ENV = re.compile(r"env\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", re.IGNORECASE)
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass(frozen=True)
class Block:
    index: int  # 1-based position among runnable blocks
    line: int  # 1-based line of the opening fence
    lang: str
    script: str
    expect_fail: bool = False
    output: tuple[str, ...] = ()  # transcript lines shown after the commands, blank ones dropped
    check_output: bool = False

    def missing_output(self, actual: str) -> str | None:
        """The first transcript line that isn't in the real output, in order. Extra real lines are fine."""
        lines = iter(ANSI.sub("", ln).rstrip() for ln in actual.splitlines())
        for expected in self.output:
            if not any(line == expected for line in lines):
                return expected
        return None

    @property
    def summary(self) -> str:
        first = next((ln.strip() for ln in self.script.splitlines() if ln.strip()), "")
        return first if len(first) <= 60 else first[:57] + "..."


@dataclass
class Document:
    blocks: list[Block] = field(default_factory=list)
    skipped: list[int] = field(default_factory=list)  # fence line numbers
    image: str | None = None
    env: dict[str, str] = field(default_factory=dict)


def _directives(text: str) -> list[str]:
    return [d.strip().lower() for m in _DIRECTIVE.finditer(text) for d in m.group(1).split(",")]


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _session(body: list[str]) -> tuple[str, tuple[str, ...]]:
    """Split a terminal transcript into its '$ command' lines (with continuations) and its output lines."""
    commands: list[str] = []
    output: list[str] = []
    continuing = False
    for line in body:
        if _PROMPT.match(line):
            command = _PROMPT.sub("", line, count=1)
            commands.append(command)
            continuing = command.rstrip().endswith("\\")
        elif continuing:
            commands.append(line)
            continuing = line.rstrip().endswith("\\")
        elif line.strip():
            output.append(line.rstrip())
    return "\n".join(commands), tuple(output)


def parse(markdown: str) -> Document:
    doc = Document()
    for match in _DIRECTIVE.finditer(markdown):
        env = _ENV.fullmatch(match.group(1))
        if env:
            # The whole value is kept, commas included, so this one isn't split like the others.
            doc.env[env.group(1)] = _unquote(env.group(2))
            continue
        for part in match.group(1).split(","):
            key, _, value = part.strip().partition("=")
            if key.strip().lower() == "image" and value.strip():
                doc.image = value.strip()

    lines = markdown.splitlines()
    i = 0
    last_text = ""  # most recent non-blank line outside a block
    while i < len(lines):
        opening = _FENCE.match(lines[i])
        if not opening:
            if lines[i].strip():
                last_text = lines[i]
            i += 1
            continue
        fence, lang = opening.group(2), opening.group(3).lower()
        start = i
        body: list[str] = []
        i += 1
        while i < len(lines):
            closing = re.match(rf"^ {{0,3}}{fence[0]}{{{len(fence)},}}\s*$", lines[i])
            if closing:
                break
            body.append(lines[i])
            i += 1
        i += 1  # past the closing fence (or end of file)

        if lang not in SCRIPT_LANGS | SESSION_LANGS:
            last_text = ""
            continue
        directives = _directives(last_text)
        last_text = ""
        if "skip" in directives:
            doc.skipped.append(start + 1)
            continue

        prompt_style = lang in SESSION_LANGS or any(_PROMPT.match(b) for b in body)
        script, output = _session(body) if prompt_style else ("\n".join(body), ())
        if not script.strip():
            continue
        doc.blocks.append(
            Block(
                len(doc.blocks) + 1,
                start + 1,
                lang,
                script.strip("\n") + "\n",
                expect_fail="expect-fail" in directives,
                output=output,
                check_output="check-output" in directives,
            )
        )
    return doc
