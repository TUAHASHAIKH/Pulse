"""
The practice app for Pulse Guard: one good release and five broken ones.

    python practice.py release good
    python practice.py release code-error
    python practice.py traffic
    python practice.py remove

Run it with the orchestrator's Python (it needs the `docker` package).
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import docker

HERE = Path(__file__).resolve().parent
FAULTS = {
    "code-error": "renaming fails when a request has no title (needs traffic)",
    "crash-loop": "crashes every time it starts",
    "bad-config": "needs a setting that nobody added",
    "memory-leak": "uses more memory every second",
    "frozen": "stops answering after 8 seconds",
}
NAME = "practice-app"
OURS = {"pulse.practice": "true"}
PORT = 4100


def build(client: docker.DockerClient, release: str) -> str:
    tag = f"pulse-practice:{release}"
    with tempfile.TemporaryDirectory(prefix="pulse-practice-") as tmp:
        code = Path(tmp) / "code"
        shutil.copytree(HERE / "app", code)
        if release != "good":
            shutil.copytree(HERE / "faults" / release, code, dirs_exist_ok=True)
        shutil.copy(HERE / "Dockerfile", code)
        client.images.build(path=str(code), tag=tag, rm=True, labels=OURS)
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
    commands.add_parser("remove", help="stop and remove the practice app")
    args = parser.parse_args()

    if args.command == "traffic":
        print("Replies by status (0 = no answer):", traffic(args.seconds))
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
