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
    args = parser.parse_args()

    project = Path(os.environ.get("PULSE_PROJECT_ROOT") or Path.cwd())
    guard = Guard(DockerConnector(), Store(project), args.apps, say=lambda text: print(text, flush=True))
    print(f"Pulse Guard: {', '.join(args.apps) or f'containers labelled {WATCH_LABEL}=true'}", flush=True)
    try:
        guard.run(max(1.0, args.interval))
    except KeyboardInterrupt:
        print("Guard stopped.")


if __name__ == "__main__":
    main()
