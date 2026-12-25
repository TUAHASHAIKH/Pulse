"""`pulse guard` runs this: python -m app.sentinel [app ...]"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from app.sentinel.docker_connector import WATCH_LABEL, PlatformUnavailable
from app.sentinel.guard import Guard
from app.sentinel.store import Store


def main() -> int:
    parser = argparse.ArgumentParser(prog="pulse guard", description="Watch live apps and report problems")
    parser.add_argument("apps", nargs="*", help=f"names of containers or Deployments (default: those labelled {WATCH_LABEL}=true)")
    parser.add_argument("--on", choices=["docker", "kubernetes"], default="docker", help="where the apps run (default docker)")
    parser.add_argument("--context", default="", help="Kubernetes: the cluster (default: the one kubectl uses now)")
    parser.add_argument("--namespace", default="default", help="Kubernetes: the namespace (default: default)")
    parser.add_argument("--interval", type=float, default=3, help="seconds between checks (default 3)")
    parser.add_argument("--act", action="store_true", help="really restart or roll back (default: only report)")
    parser.add_argument("--github", metavar="OWNER/NAME", help="also open an issue in this private repository")
    args = parser.parse_args()

    project = Path(os.environ.get("PULSE_PROJECT_ROOT") or Path.cwd())
    apps, actions = args.apps, None
    if args.on == "kubernetes":
        from app.sentinel.kubectl import Kubectl
        from app.sentinel.kubernetes_actions import KubernetesActions
        from app.sentinel.kubernetes_connector import KubernetesConnector
        kubectl = Kubectl(args.context)
        connector = KubernetesConnector(kubectl, args.namespace)
        try:
            connector.connect()  # fixes the cluster before anything else happens
        except PlatformUnavailable as e:
            print(f"Can't use Kubernetes: {e}", flush=True)
            return 2
        apps = [connector.full_name(app) for app in apps]
        actions = KubernetesActions(kubectl) if args.act else None
        print(f"Kubernetes cluster: {kubectl.context}", flush=True)
    else:
        from app.sentinel.docker_connector import DockerConnector
        connector = DockerConnector()
        if args.act:
            from app.sentinel.docker_actions import DockerActions
            actions = DockerActions()
    guard = Guard(connector, Store(project), apps, say=lambda text: print(text, flush=True), actions=actions)
    if args.github:
        from app.integrations.github_issues import GitHub, GitHubError, own_token
        from app.sentinel.mailbox import Mailbox
        try:
            github = GitHub(args.github, own_token())
            github.require_private()
        except GitHubError as e:
            print(f"Can't use GitHub: {e}", flush=True)
            return 2
        guard.news = Mailbox(github, guard.store, guard.say)
        print(f"Incidents also go to private GitHub issues in {args.github}", flush=True)
    print(f"Pulse Guard: {', '.join(apps) or f'apps labelled {WATCH_LABEL}=true'}", flush=True)
    try:
        guard.run(max(1.0, args.interval))
    except KeyboardInterrupt:
        guard.finish()
        print("Guard stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
