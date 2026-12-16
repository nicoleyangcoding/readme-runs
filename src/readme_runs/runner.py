"""Run blocks one after another in a single, persistent shell session.

Each block runs through a small wrapper that restores the previous block's working
directory and exported variables, then saves them again on exit. That makes a
README behave like someone typing it into one terminal.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

DEFAULT_IMAGE = "ubuntu:24.04"
ENGINES = ("docker", "podman")
# Local environments built on the host would be wrong (or huge) inside a fresh environment.
SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".tox", ".mypy_cache", ".pytest_cache"}
_SKIP_COPY = shutil.ignore_patterns(*SKIP_DIRS)
_RESERVED_ENV = {"RR_STATE", "RR_WORK"}

WRAPPER = r"""
state="$RR_STATE"
cd "$(cat "$state/cwd" 2>/dev/null || echo "$RR_WORK")"
[ -f "$state/env" ] && . "$state/env" >/dev/null 2>&1
save() {
  pwd > "$state/cwd"
  export -p | grep -vE '^(declare -x|export) (PWD|OLDPWD|SHLVL|_|RR_STATE|RR_WORK|HOME|HOSTNAME)=' \
    > "$state/env" || true
}
trap save EXIT
set -e
if [ -n "$BASH_VERSION" ]; then set -o pipefail; fi
. "$state/block.sh"
"""


def block_env(env: dict[str, str] | None) -> dict[str, str]:
    """Variables every block starts with: CI=true, then the README's own env= comments."""
    return {"CI": "true", **{k: v for k, v in (env or {}).items() if k not in _RESERVED_ENV}}


class RunnerError(Exception):
    pass


@dataclass(frozen=True)
class Outcome:
    code: int
    output: str
    seconds: float
    timed_out: bool = False


def find_engine(engine: str | None = None) -> str:
    """The engine asked for, or the first one installed."""
    for name in [engine] if engine else ENGINES:
        if shutil.which(name):
            return name
    if engine:
        raise RunnerError(f"{engine.title()} isn't installed or isn't on PATH. Install it, or use --local.")
    raise RunnerError("Neither Docker nor Podman is on PATH. Install one of them, or use --local.")


class ContainerRunner:
    def __init__(
        self,
        source: Path,
        image: str = DEFAULT_IMAGE,
        network: bool = True,
        env: dict[str, str] | None = None,
        engine: str = "docker",
    ):
        self.source, self.image, self.network = source, image, network
        self.engine = engine
        self.env = block_env(env)
        self.name = f"readme-runs-{uuid.uuid4().hex[:10]}"
        self.shell = "sh"

    def _engine(self, *args: str, input_text: str | None = None, timeout: float | None = None):
        return subprocess.run(
            [self.engine, *args],
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def start(self) -> None:
        if self.engine == "podman":
            if self._engine("info").returncode != 0:
                raise RunnerError(
                    "Podman isn't working. On a Mac, run 'podman machine start' first, or use --local."
                )
        elif self._engine("version", "--format", "{{.Server.Version}}").returncode != 0:
            raise RunnerError("Docker is installed but not running. Start Docker, or use --local.")
        # sleep ignores SIGTERM as PID 1, and Podman's rm -f would wait 10 seconds before killing it.
        args = ["run", "-d", "--rm", "--stop-signal", "KILL", "--name", self.name]
        args += ["-e", "RR_STATE=/tmp/readme-runs", "-e", "RR_WORK=/work"]
        for name, value in self.env.items():
            args += ["-e", f"{name}={value}"]
        if not self.network:
            args += ["--network", "none"]
        result = self._engine(*args, "--entrypoint", "sleep", self.image, "infinity", timeout=600)
        if result.returncode != 0:
            raise RunnerError(f"Couldn't start image '{self.image}': {result.stderr.strip()}")
        found = self._engine(
            "exec", self.name, "sh", "-c", "mkdir -p /tmp/readme-runs /work; command -v bash || true"
        )
        if found.returncode != 0:
            raise RunnerError(f"Couldn't prepare the container: {found.stderr.strip()}")
        self._copy_project()
        self.shell = "bash" if found.stdout.strip() else "sh"
        self._engine(
            "exec", "-i", self.name, "sh", "-c", "cat > /tmp/readme-runs/wrapper.sh", input_text=WRAPPER
        )

    def _copy_project(self) -> None:
        # Stream a tar instead of bind-mounting: works with remote Docker and VMs that only share $HOME.
        with tempfile.TemporaryFile() as archive:
            with tarfile.open(fileobj=archive, mode="w") as tar:
                tar.add(self.source, arcname=".", filter=_tar_filter)
            archive.seek(0)
            result = subprocess.run(
                [self.engine, "cp", "-", f"{self.name}:/work"],
                stdin=archive,
                capture_output=True,
                check=False,
            )
        if result.returncode != 0:
            message = result.stderr.decode("utf-8", "replace").strip()
            raise RunnerError(f"Couldn't copy the project into the container: {message}")

    def run(self, script: str, timeout: float) -> Outcome:
        self._engine(
            "exec", "-i", self.name, "sh", "-c", "cat > /tmp/readme-runs/block.sh", input_text=script
        )
        began = time.monotonic()
        try:
            result = subprocess.run(
                [self.engine, "exec", "-w", "/work", self.name, self.shell, "/tmp/readme-runs/wrapper.sh"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            self.stop()
            return Outcome(124, _text(exc.output), time.monotonic() - began, timed_out=True)
        return Outcome(result.returncode, result.stdout, time.monotonic() - began)

    def stop(self) -> None:
        self._engine("rm", "-f", self.name)


class LocalRunner:
    """Runs on this machine in a temporary copy of the project. Not isolated."""

    def __init__(self, source: Path, env: dict[str, str] | None = None):
        self.source = source
        self.env = block_env(env)
        self.temp = Path(tempfile.mkdtemp(prefix="readme-runs-"))
        self.work = self.temp / "work"
        self.state = self.temp / "state"
        self.shell = shutil.which("bash") or shutil.which("sh") or "sh"

    def start(self) -> None:
        shutil.copytree(self.source, self.work, symlinks=True, ignore=_SKIP_COPY)
        self.state.mkdir()
        (self.state / "wrapper.sh").write_text(WRAPPER, encoding="utf-8")

    def run(self, script: str, timeout: float) -> Outcome:
        (self.state / "block.sh").write_text(script, encoding="utf-8")
        env = {**os.environ, **self.env, "RR_STATE": str(self.state), "RR_WORK": str(self.work)}
        began = time.monotonic()
        proc = subprocess.Popen(
            [self.shell, str(self.state / "wrapper.sh")],
            cwd=self.work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
        )
        try:
            output, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            output, _ = proc.communicate()
            return Outcome(124, output, time.monotonic() - began, timed_out=True)
        return Outcome(proc.returncode, output, time.monotonic() - began)

    def stop(self) -> None:
        shutil.rmtree(self.temp, ignore_errors=True)


def _tar_filter(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if any(part in SKIP_DIRS for part in Path(info.name).parts):
        return None
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    return info


def _text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value or ""
