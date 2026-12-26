"""
Runs `kubectl`, always against the one cluster chosen when Guard starts: a later
`kubectl config use-context` in another terminal must not move Guard to it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from app.sentinel.docker_connector import PlatformUnavailable

NEW_GROUP = {"creationflags": 0x00000200} if os.name == "nt" else {"start_new_session": True}


class KubectlError(Exception):
    @property
    def not_found(self) -> bool:
        return "(NotFound)" in str(self)


def find_kubectl() -> str:
    found = shutil.which("kubectl")
    if found:
        return found
    for root in (os.environ.get("LOCALAPPDATA", "") + "/Programs/DockerDesktop", os.environ.get("PROGRAMFILES", "") + "/Docker/Docker"):
        path = Path(root) / "resources" / "bin" / "kubectl.exe"  # Docker Desktop brings its own
        if path.is_file():
            return str(path)
    raise PlatformUnavailable("kubectl is not installed")


class Kubectl:
    def __init__(self, context: str = "") -> None:
        self.context = context
        self._program = ""

    def connect(self) -> None:
        self._program = self._program or find_kubectl()
        if not self.context:
            try:
                self.context = self._run(["config", "current-context"], 10).strip()
            except KubectlError:
                raise PlatformUnavailable("no cluster is selected; choose one with --context") from None
        try:
            self.call("get", "--raw", "/version")
        except KubectlError as e:
            raise PlatformUnavailable(str(e)) from e

    def call(self, *args: str, timeout: float = 15) -> str:
        return self._run([f"--context={self.context}", f"--request-timeout={int(timeout)}s", *args], timeout + 5)

    def _run(self, args: list[str], timeout: float) -> str:
        try:
            # in its own group: Ctrl+C stops Guard, not a rollback that has begun
            done = subprocess.run(
                [self._program, *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                text=True, encoding="utf-8", errors="replace", **NEW_GROUP,
            )
        except subprocess.TimeoutExpired:
            raise KubectlError(f"kubectl gave no answer in {timeout:.0f} seconds") from None
        except OSError as e:
            raise KubectlError(f"kubectl can't be started ({e})") from e
        if done.returncode:
            said = done.stderr.strip().splitlines() or [f"kubectl stopped with code {done.returncode}"]
            raise KubectlError(said[-1].strip()[:300])  # the lines before it are notes for kubectl's developers
        return done.stdout
