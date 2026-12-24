"""`pulse guard` runs this: python -m app.sentinel [app ...]"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from app.sentinel.docker_connector import WATCH_LABEL, DockerConnector
from app.sentinel.guard import Guard
from app.sentinel.store import Store


def main() -> None:
    parser = argparse.ArgumentParser(prog="pulse guard", description="Watch live apps and report problems")
    parser.add_argument("apps", nargs="*", help=f"container names (default: containers labelled {WATCH_LABEL}=true)")
    parser.add_argument("--interval", type=float, default=3, help="seconds between checks (default 3)")
    parser.add_argument("--act", action="store_true", help="really restart or roll back (default: only report)")
    args = parser.parse_args()

    project = Path(os.environ.get("PULSE_PROJECT_ROOT") or Path.cwd())
    actions = None
    if args.act:
        from app.sentinel.docker_actions import DockerActions
        actions = DockerActions()
    guard = Guard(DockerConnector(), Store(project), args.apps, say=lambda text: print(text, flush=True), actions=actions)
    print(f"Pulse Guard: {', '.join(args.apps) or f'containers labelled {WATCH_LABEL}=true'}", flush=True)
    try:
        guard.run(max(1.0, args.interval))
    except KeyboardInterrupt:
        guard.finish()
        print("Guard stopped.")


if __name__ == "__main__":
    main()
