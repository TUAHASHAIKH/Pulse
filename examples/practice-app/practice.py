"""
The practice app for Pulse Guard: one good release and five broken ones.

    python practice.py release good
    python practice.py release code-error
    python practice.py traffic
    python practice.py connect <owner/name>
    python practice.py remove

Run it with the orchestrator's Python (it needs the `docker` package).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import docker

HERE = Path(__file__).resolve().parent
CODE = HERE.parents[1] / ".pulse" / "practice-app"  # the app's own git repository, made by this script
FAULTS = {
    "code-error": "renaming fails when a request has no title (needs traffic)",
    "crash-loop": "crashes every time it starts",
    "bad-config": "needs a setting that nobody added",
    "memory-leak": "uses more memory every second",
    "frozen": "stops answering after 8 seconds",
}
COMMITS = {
    "good": "To-do list API",
    "code-error": "Simplify how a task is changed",
    "crash-loop": "Start with some default tasks",
    "bad-config": "Read the storage address from a setting",
    "memory-leak": "Keep a history of recent activity",
    "frozen": "Clean up old activity in the background",
}
NAME = "practice-app"
OURS = {"pulse.practice": "true"}
PORT = 4100


def _git(*args: str) -> str:
    # The same author and date every time, so the same code always gets the same commit id
    fixed = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER") for what, value in
             {"NAME": "Practice", "EMAIL": "practice@example.invalid", "DATE": "2026-01-01T00:00:00Z"}.items()}
    options = ("-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}")
    done = subprocess.run(["git", *options, *args], cwd=CODE, env={**os.environ, **fixed}, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"git {args[0]} failed in {CODE}: {done.stderr.strip()}")
    return done.stdout.strip()


def _copy(source: Path) -> None:
    for file in source.rglob("*"):
        if file.is_file():
            target = CODE / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.read_bytes().replace(b"\r\n", b"\n"))


def commit(release: str) -> str:
    """Put the release's code in the app's repository, as a team would, and return the commit id."""
    if not (CODE / ".git").exists():
        CODE.mkdir(parents=True, exist_ok=True)
        _git("init", "-q")
    elif _git("status", "--porcelain"):
        raise SystemExit(f"There are changes in {CODE} that are not committed. Commit them or delete that folder, then try again.")
    _git("checkout", "-q", "--orphan", "next")
    for step in ["good"] if release == "good" else ["good", release]:
        _copy(HERE / "app" if step == "good" else HERE / "faults" / step)
        if step == "good":
            shutil.copy(HERE / "Dockerfile", CODE)
            workflow = CODE / ".github" / "workflows" / "pulse-heal.yml"
            workflow.parent.mkdir(parents=True, exist_ok=True)
            workflow.write_bytes((HERE / "pulse-heal.yml").read_bytes().replace(b"\r\n", b"\n"))
        _git("add", "--all")
        _git("commit", "-q", "--allow-empty", "-m", COMMITS[step])
    _git("checkout", "-q", "-B", "main")
    _git("branch", "-q", "-D", "next")
    return _git("rev-parse", "HEAD")


def connect(repo: str) -> None:
    """Put every release on GitHub: the good one on main, each broken one on its own branch."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", repo):
        raise SystemExit("Give the repository as owner/name.")
    branches = []
    for fault in FAULTS:
        commit(fault)
        branches.append(f"release/{fault}")
        _git("branch", "-f", branches[-1])
    commit("good")
    if "origin" in _git("remote").split():
        _git("remote", "remove", "origin")
    _git("remote", "add", "origin", f"https://github.com/{repo}.git")
    _git("push", "origin", "main", *branches)


def build(client: docker.DockerClient, release: str) -> str:
    tag = f"pulse-practice:{release}"
    labels = {**OURS, "org.opencontainers.image.revision": commit(release)}
    with tempfile.TemporaryDirectory(prefix="pulse-practice-") as tmp:
        code = Path(tmp) / "code"
        shutil.copytree(CODE, code, ignore=shutil.ignore_patterns(".git", ".github"))
        client.images.build(path=str(code), tag=tag, rm=True, labels=labels)
    return tag


def remove(client: docker.DockerClient, name: str = NAME) -> None:
    """Also removes the copies that Guard put aside when it rolled back."""
    for container in client.containers.list(all=True):
        if container.name != name and not container.name.startswith(f"{name}-pulse-replaced-"):
            continue
        if container.labels.get("pulse.practice") != "true":
            raise SystemExit(f"A container named {container.name} exists but is not the practice app. It was left alone.")
        container.remove(force=True)


def release(client: docker.DockerClient, which: str, name: str = NAME, port: int = PORT) -> None:
    tag = build(client, which)
    remove(client, name)
    client.containers.run(
        tag,
        name=name,
        detach=True,
        labels=OURS,
        ports={"4000/tcp": ("127.0.0.1", port)},
        restart_policy={"Name": "unless-stopped"},
        mem_limit="128m",
        memswap_limit="128m",
        nano_cpus=500_000_000,
    )


def _call(method: str, path: str, body: dict | None = None, port: int = PORT) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as e:
        return e.code, {}
    except OSError:
        return 0, {}


def traffic(seconds: int, port: int = PORT) -> dict[int, int]:
    """Ordinary use: add a task, rename it, tick it off. Returns replies by status."""
    seen: dict[int, int] = {}
    end = time.time() + seconds
    while time.time() < end:
        status, todo = _call("POST", "/todos", {"title": "Buy milk"}, port)
        replies = [status]
        if "id" in todo:
            replies.append(_call("PUT", f"/todos/{todo['id']}", {"title": "Buy bread"}, port)[0])
            replies.append(_call("PUT", f"/todos/{todo['id']}", {"done": True}, port)[0])
        for code in replies:
            seen[code] = seen.get(code, 0) + 1
        time.sleep(1)
    return seen


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Pulse practice app")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("release", help="build and start a release").add_argument("name", choices=["good", *FAULTS])
    commands.add_parser("traffic", help="use the app like a normal user").add_argument("--seconds", type=int, default=30)
    commands.add_parser("connect", help="put the app in your own empty, private GitHub repository").add_argument("repo")
    commands.add_parser("remove", help="stop and remove the practice app")
    args = parser.parse_args()

    if args.command == "traffic":
        print("Replies by status (0 = no answer):", traffic(args.seconds))
        return
    if args.command == "connect":
        connect(args.repo)
        print(f"The practice app is in {args.repo}: main is the good release, release/... are the broken ones.")
        return
    client = docker.from_env()
    if args.command == "remove":
        remove(client)
        print("Practice app removed.")
        return
    release(client, args.name)
    print(f"Released '{args.name}': {FAULTS.get(args.name, 'works normally')}")
    print(f"http://127.0.0.1:{PORT}/todos")


if __name__ == "__main__":
    main()
