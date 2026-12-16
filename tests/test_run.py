from __future__ import annotations

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from readme_runs.cli import main
from readme_runs.runner import ENGINES, RunnerError, find_engine


def engine_available(name: str) -> bool:
    if not shutil.which(name):
        return False
    return subprocess.run([name, "info"], capture_output=True, check=False).returncode == 0


each_engine = pytest.mark.parametrize(
    "engine",
    [
        pytest.param(name, marks=pytest.mark.skipif(not engine_available(name), reason=f"no {name}"))
        for name in ENGINES
    ],
)

STATEFUL = """
```bash
mkdir -p out && cd out
export NAME=world
echo "$NAME" > greeting.txt
```

```console
$ test "$(basename "$PWD")" = out
$ cat greeting.txt
world
$ test -f ../data.txt
```
"""


def write(tmp_path: Path, text: str, name: str = "README.md") -> Path:
    (tmp_path / "data.txt").write_text("x\n")
    path = tmp_path / name
    path.write_text(text)
    return path


def test_local_keeps_directory_and_exports(tmp_path, capsys):
    readme = write(tmp_path, STATEFUL)
    assert main([str(readme), "--local"]) == 0
    assert "All 2 block(s) passed." in capsys.readouterr().out
    assert not (tmp_path / "out").exists()  # ran in a copy


def test_local_stops_at_first_failure(tmp_path, capsys):
    readme = write(
        tmp_path, "```bash\necho one\n```\n\n```bash\necho boom; false\n```\n\n```bash\necho never\n```\n"
    )
    assert main([str(readme), "--local"]) == 1
    out = capsys.readouterr().out
    assert "Block 2 (line 5) failed: exit code 1" in out and "boom" in out and "never" not in out


def test_pipefail_and_errexit(tmp_path):
    readme = write(tmp_path, "```bash\nfalse | cat\necho should not run\n```\n")
    assert main([str(readme), "--local"]) == 1


def test_timeout(tmp_path, capsys):
    readme = write(tmp_path, "```bash\nsleep 20\n```\n")
    assert main([str(readme), "--local", "--timeout", "1"]) == 1
    assert "timed out after 1s" in capsys.readouterr().out


def test_stdin_is_closed(tmp_path):
    readme = write(tmp_path, "```bash\nread -r answer || echo no input\n```\n")
    assert main([str(readme), "--local", "--timeout", "5"]) == 0


def test_list_and_missing_file(tmp_path, capsys):
    readme = write(tmp_path, STATEFUL)
    assert main([str(readme), "--list"]) == 0
    assert "2 block(s) would run" in capsys.readouterr().out
    assert main([str(tmp_path / "nope.md")]) == 2


def test_no_blocks(tmp_path, capsys):
    readme = write(tmp_path, "# Nothing to run\n")
    assert main([str(readme), "--local"]) == 0
    assert "No bash" in capsys.readouterr().out


@each_engine
def test_container_end_to_end(engine, tmp_path, capsys):
    readme = write(tmp_path, STATEFUL)
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "skip.txt").write_text("x")
    assert main([str(readme), "--engine", engine, "--image", "docker.io/library/alpine:3.20"]) == 0


@each_engine
def test_container_missing_command_hint(engine, tmp_path, capsys):
    readme = write(tmp_path, "```bash\nnot-a-real-tool --version\n```\n")
    assert main([str(readme), "--engine", engine, "--image", "docker.io/library/alpine:3.20"]) == 1
    assert "Hint: 'not-a-real-tool' isn't installed" in capsys.readouterr().out


@each_engine
def test_container_bad_image(engine, tmp_path, capsys):
    readme = write(tmp_path, "```bash\necho hi\n```\n")
    assert main([str(readme), "--engine", engine, "--image", "localhost/does-not-exist:0"]) == 2
    assert "Couldn't start image" in capsys.readouterr().err


def fake_path(tmp_path, monkeypatch, *names):
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in names:
        (folder / name).write_text("#!/bin/sh\nexit 1\n")
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(folder))


def test_find_engine_prefers_docker(tmp_path, monkeypatch):
    fake_path(tmp_path, monkeypatch, "docker", "podman")
    assert find_engine() == "docker"
    assert find_engine("podman") == "podman"


def test_find_engine_falls_back_to_podman(tmp_path, monkeypatch):
    fake_path(tmp_path, monkeypatch, "podman")
    assert find_engine() == "podman"
    with pytest.raises(RunnerError, match="Docker isn't installed"):
        find_engine("docker")


def test_no_engine_installed(tmp_path, monkeypatch, capsys):
    readme = write(tmp_path, "```bash\necho hi\n```\n")
    fake_path(tmp_path, monkeypatch)
    assert main([str(readme)]) == 2
    assert "Neither Docker nor Podman" in capsys.readouterr().err


def test_engine_not_running(tmp_path, monkeypatch, capsys):
    readme = write(tmp_path, "```bash\necho hi\n```\n")
    fake_path(tmp_path, monkeypatch, "docker", "podman")
    assert main([str(readme)]) == 2
    assert "Docker is installed but not running" in capsys.readouterr().err
    assert main([str(readme), "--engine", "podman"]) == 2
    assert "podman machine start" in capsys.readouterr().err


def test_expect_fail_passes_when_block_fails(tmp_path, capsys):
    readme = write(
        tmp_path,
        "<!-- readme-runs: expect-fail -->\n```bash\necho before > state.txt\nfalse\n```\n\n"
        "```bash\ncat state.txt\n```\n",
    )
    assert main([str(readme), "--local"]) == 0
    out = capsys.readouterr().out
    assert "failed as expected" in out and "All 2 block(s) passed." in out


def test_expect_fail_fails_when_block_succeeds(tmp_path, capsys):
    readme = write(tmp_path, "<!-- readme-runs: expect-fail -->\n```bash\ntrue\n```\n")
    assert main([str(readme), "--local"]) == 1
    assert "expected it to fail, but it exited 0" in capsys.readouterr().out


def test_expect_fail_still_fails_on_timeout(tmp_path, capsys):
    readme = write(tmp_path, "<!-- readme-runs: expect-fail -->\n```bash\nsleep 20\n```\n")
    assert main([str(readme), "--local", "--timeout", "1"]) == 1
    assert "timed out after 1s" in capsys.readouterr().out


ENV_README = """<!-- readme-runs: env GREETING="hello, world" -->
<!-- readme-runs: env CI=false -->

```bash
test "$GREETING" = "hello, world"
test "$CI" = false
test -n "$RR_STATE"
```
"""


def test_env_directive_local(tmp_path, capsys):
    readme = write(tmp_path, ENV_README)
    assert main([str(readme), "--local"]) == 0
    assert main([str(readme), "--list"]) == 0
    assert "env: GREETING, CI" in capsys.readouterr().out


def test_env_directive_cannot_replace_internal_variables(tmp_path):
    readme = write(tmp_path, "<!-- readme-runs: env RR_WORK=/nowhere -->\n```bash\ntest -f data.txt\n```\n")
    assert main([str(readme), "--local"]) == 0


@each_engine
def test_container_env_directive(engine, tmp_path):
    readme = write(tmp_path, ENV_README)
    assert main([str(readme), "--engine", engine, "--image", "docker.io/library/alpine:3.20"]) == 0


THREE = "```bash\necho one > one.txt\n```\n\n```bash\ncat one.txt\n```\n\n```bash\necho three\n```\n"


def test_from_runs_earlier_blocks_quietly(tmp_path, capsys):
    readme = write(tmp_path, THREE)
    assert main([str(readme), "--local", "--from", "2"]) == 0
    out = capsys.readouterr().out
    assert "after 1 setup block(s)" in out
    assert " 1. line" not in out and " 2. line" in out and " 3. line" in out
    assert "All 2 block(s) passed." in out


def test_from_reports_failing_setup_block(tmp_path, capsys):
    readme = write(tmp_path, "```bash\nfalse\n```\n\n```bash\necho two\n```\n")
    assert main([str(readme), "--local", "--from", "2"]) == 1
    out = capsys.readouterr().out
    assert "Setup block 1 ran before --from 2 and failed." in out
    assert "Block 1 (line 1) failed: exit code 1" in out


def test_from_out_of_range(tmp_path, capsys):
    readme = write(tmp_path, THREE)
    assert main([str(readme), "--local", "--from", "4"]) == 2
    assert "has blocks 1-3" in capsys.readouterr().err
    assert main([str(readme), "--local", "--from", "0"]) == 2


def read_junit(path: Path):
    suite = ET.parse(path).getroot().find("testsuite")
    return suite, suite.findall("testcase")


def test_junit_report(tmp_path, capsys):
    readme = write(
        tmp_path,
        "```bash\nprintf '\\033[32mgreen\\033[0m\\n'\n```\n\n"
        "```bash\necho boom; exit 3\n```\n\n```bash\necho never\n```\n",
    )
    report = tmp_path / "out" / "junit.xml"
    report.parent.mkdir()
    assert main([str(readme), "--local", "--junit", str(report)]) == 1
    suite, cases = read_junit(report)
    assert suite.get("name") == "README.md"
    assert (suite.get("tests"), suite.get("failures"), suite.get("skipped")) == ("3", "1", "1")
    assert cases[0].get("name") == "1. line 1: printf '\\033[32mgreen\\033[0m\\n'"
    assert cases[0].find("system-out").text == "green\n"
    failure = cases[1].find("failure")
    assert failure.get("message") == "exit code 3" and "boom" in failure.text
    assert cases[2].find("skipped") is not None


def test_junit_with_from_leaves_out_setup_blocks(tmp_path, capsys):
    readme = write(tmp_path, "```bash\necho setup\n```\n\n```bash\necho checked\n```\n")
    report = tmp_path / "junit.xml"
    assert main([str(readme), "--local", "--from", "2", "--junit", str(report)]) == 0
    suite, cases = read_junit(report)
    assert suite.get("failures") == "0" and [c.get("name") for c in cases] == ["2. line 5: echo checked"]


def test_junit_failing_setup_block(tmp_path, capsys):
    readme = write(tmp_path, "```bash\nfalse\n```\n\n```bash\necho a\n```\n\n```bash\necho b\n```\n")
    report = tmp_path / "junit.xml"
    assert main([str(readme), "--local", "--from", "3", "--junit", str(report)]) == 1
    _, cases = read_junit(report)
    assert cases[0].find("failure") is not None and cases[0].get("name").startswith("1. ")
    assert [c.get("name")[:2] for c in cases[1:]] == ["3."]


def test_junit_unwritable_path(tmp_path, capsys):
    readme = write(tmp_path, "```bash\ntrue\n```\n")
    assert main([str(readme), "--local", "--junit", str(tmp_path / "missing" / "junit.xml")]) == 2
    assert "couldn't write" in capsys.readouterr().err


def test_several_files_each_run_fresh(tmp_path, capsys):
    first = write(tmp_path, "```bash\necho one > state.txt\n```\n")
    second = write(tmp_path, "```bash\ntest ! -f state.txt\n```\n", name="INSTALL.md")
    assert main([str(first), str(second), "--local"]) == 0
    out = capsys.readouterr().out
    assert f"from {first} locally" in out and f"from {second} locally" in out
    assert "2 of 2 file(s) passed." in out


def test_several_files_keep_going_after_a_failure(tmp_path, capsys):
    first = write(tmp_path, "```bash\nfalse\n```\n")
    second = write(tmp_path, "```bash\necho two\n```\n", name="INSTALL.md")
    assert main([str(first), str(second), "--local"]) == 1
    out = capsys.readouterr().out
    assert "Block 1 (line 1) failed" in out and "echo two" in out
    assert "1 of 2 file(s) passed." in out and f"Failed: {first}" in out


def test_several_files_missing_one_runs_nothing(tmp_path, capsys):
    first = write(tmp_path, "```bash\necho ran\n```\n")
    assert main([str(first), str(tmp_path / "nope.md"), "--local"]) == 2
    captured = capsys.readouterr()
    assert "nope.md not found" in captured.err and "Running" not in captured.out


def test_several_files_list(tmp_path, capsys):
    first = write(tmp_path, THREE)
    second = write(tmp_path, "# Nothing\n", name="INSTALL.md")
    assert main([str(first), str(second), "--list"]) == 0
    out = capsys.readouterr().out
    assert f"{first}\n" in out and "3 block(s) would run from README.md." in out
    assert f"{second}\n" in out and "0 block(s) would run from INSTALL.md." in out


def test_from_needs_a_single_file(tmp_path, capsys):
    first = write(tmp_path, THREE)
    second = write(tmp_path, THREE, name="INSTALL.md")
    assert main([str(first), str(second), "--local", "--from", "2"]) == 2
    assert "--from works with one file at a time" in capsys.readouterr().err


def test_junit_one_suite_per_file(tmp_path, capsys):
    (tmp_path / "docs").mkdir()
    first = write(tmp_path, "```bash\necho a\n```\n")
    second = write(tmp_path, "```bash\nexit 4\n```\n", name="docs/README.md")
    empty = write(tmp_path, "# Nothing\n", name="docs/EMPTY.md")
    report = tmp_path / "junit.xml"
    assert main([str(first), str(second), str(empty), "--local", "--junit", str(report)]) == 1
    root = ET.parse(report).getroot()
    assert (root.get("tests"), root.get("failures")) == ("2", "1")
    suites = root.findall("testsuite")
    assert [s.get("name") for s in suites] == [str(first), str(second)]
    assert suites[1].find("testcase/failure").get("message") == "exit code 4"


CHECKED = """<!-- readme-runs: check-output -->
```console
$ printf 'Hello\\nwarning: noisy\\nDone\\n'
Hello
Done
```
"""


def test_check_output_passes_when_lines_appear(tmp_path, capsys):
    readme = write(tmp_path, CHECKED)
    assert main([str(readme), "--local"]) == 0
    assert "All 1 block(s) passed." in capsys.readouterr().out


def test_check_output_fails_on_a_missing_line(tmp_path, capsys):
    readme = write(tmp_path, CHECKED.replace("Done\n```", "Finished\n```"))
    assert main([str(readme), "--local"]) == 1
    assert "output has no line matching 'Finished'" in capsys.readouterr().out


def test_output_is_ignored_unless_asked(tmp_path, capsys):
    readme = write(tmp_path, "```console\n$ echo real\nshown in the docs\n```\n")
    assert main([str(readme), "--local"]) == 0
    assert main([str(readme), "--local", "--check-output"]) == 1
    assert "no line matching 'shown in the docs'" in capsys.readouterr().out


def test_list_marks_checked_blocks(tmp_path, capsys):
    readme = write(tmp_path, CHECKED)
    assert main([str(readme), "--list"]) == 0
    assert "(output checked)" in capsys.readouterr().out


def test_junit_reports_output_mismatch(tmp_path):
    readme = write(tmp_path, CHECKED.replace("Done\n```", "Finished\n```"))
    report = tmp_path / "report.xml"
    assert main([str(readme), "--local", "--junit", str(report)]) == 1
    failure = ET.parse(report).getroot().find("testsuite/testcase/failure")
    assert failure is not None and "Finished" in failure.get("message")
