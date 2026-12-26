"""
Read an app's state from Docker.

Read-only on purpose: Docker access is close to full control of the machine, so
this file only holds the few calls Guard needs.
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any, Optional

from app.sentinel.log_errors import LogLine
from app.sentinel.models import Exit, Release, Snapshot

WATCH_LABEL = "pulse.guard"
COMMIT_LABEL = "org.opencontainers.image.revision"
RESTORED_LABEL = "pulse.guard.restored"            # on containers Guard rolled back
DATABASE_LABEL = "pulse.database-change"           # set by the owner: this release changed the database
SET_ASIDE = "-pulse-replaced-"                     # in the name of a container Guard replaced
LOG_LINES = 2000
CLOCK_CHECK = 300  # seconds; clocks drift apart when a laptop sleeps
_TIME = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)$")
KILLED = 137  # exit code when the system kills a process


class PlatformUnavailable(Exception):
    """Docker can't be reached right now."""


def parse_time(text: str) -> float:
    """Docker's times have nanoseconds, which datetime can't read."""
    match = _TIME.match(text)
    if not match:
        raise ValueError(f"not a time: {text}")
    zone = "+00:00" if match[3] == "Z" else match[3]
    return datetime.fromisoformat(match[1] + zone).timestamp() + float(f"0.{match[2] or 0}")


def read_log(raw: bytes) -> list[LogLine]:
    lines: list[LogLine] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        stamp, _, text = line.partition(" ")
        try:
            lines.append((parse_time(stamp), text))
        except ValueError:
            continue
    return lines


def failing_since(health: dict) -> Optional[float]:
    """Start of the first failed check in a row. Docker keeps only the last five."""
    first = None
    for check in reversed(health.get("Log") or []):
        if check.get("ExitCode") == 0:
            break
        first = check.get("Start")
    return parse_time(first) if first else None


def read_exits(events: list[dict]) -> list[Exit]:
    """Exits nobody asked for. `docker stop`, `kill` and `rm` send a signal first."""
    exits: list[Exit] = []
    asked = out_of_memory = False
    for event in events:
        action = event.get("Action", "")
        if action == "kill":
            asked = True
        elif action == "oom":
            out_of_memory = True
        elif action == "start":
            asked = out_of_memory = False
        elif action == "die":
            code = int(event.get("Actor", {}).get("Attributes", {}).get("exitCode", 0) or 0)
            if not asked:
                exits.append(Exit(at=event["timeNano"] / 1e9, code=code, out_of_memory=out_of_memory or code == KILLED))
            asked = out_of_memory = False
    return exits


class DockerConnector:
    name = "docker"

    def __init__(self, client: Any = None) -> None:
        self._client = client
        self._offset = self._clock_checked = 0.0

    def connect(self) -> None:
        import docker
        try:
            if self._client is None:
                self._client = docker.from_env(timeout=10)
            self._check_clock()
        except Exception as e:
            self._client = None
            raise PlatformUnavailable(str(e)) from e

    def now(self) -> float:
        """By Docker's clock, because it says when things happened."""
        if not 0 <= time.time() - self._clock_checked < CLOCK_CHECK:
            try:
                self._check_clock()
            except Exception:
                pass  # out of reach: the next question says so
        return time.time() + self._offset

    def _check_clock(self) -> None:
        """Docker Desktop runs in a virtual machine whose clock can differ from ours."""
        self._clock_checked = time.time()
        self._offset = parse_time(self._client.info()["SystemTime"]) - time.time()

    def _ask(self, call, *args, **kwargs):
        import docker
        try:
            return call(*args, **kwargs)
        except docker.errors.NotFound:
            return None
        except docker.errors.APIError as e:
            if e.status_code == 409:  # the container is being removed, as in any new deployment
                return None
            raise PlatformUnavailable(str(e)) from e
        except Exception as e:
            raise PlatformUnavailable(str(e)) from e

    def labelled_apps(self) -> list[str]:
        found = self._ask(self._client.containers.list, all=True, ignore_removed=True, filters={"label": f"{WATCH_LABEL}=true"})
        return sorted(c.name for c in found or [] if SET_ASIDE not in c.name)

    def snapshot(self, app: str) -> Optional[Snapshot]:
        """None when there is no such app, for example in the middle of a deployment."""
        info = self._ask(self._client.api.inspect_container, app)
        if info is None:
            return None
        state, config = info["State"], info["Config"]
        labels = config.get("Labels") or {}
        running = state["Running"] and not state.get("Restarting")
        limit = info["HostConfig"].get("Memory") or 0
        return Snapshot(
            app=app,
            instance=info["Id"],
            release=Release(
                image_id=info["Image"],
                image=config.get("Image", ""),
                commit=labels.get(COMMIT_LABEL),
                restored=labels.get(RESTORED_LABEL) == "true",
                database_change=labels.get(DATABASE_LABEL) == "true",
                created_at=parse_time(info["Created"]),
            ),
            running=running,
            health=(state.get("Health") or {}).get("Status", "none"),
            failing_since=failing_since(state.get("Health") or {}),
            memory=self._memory(info["Id"]) if running else 0,
            memory_limit=limit,
        )

    def _memory(self, instance: str) -> int:
        stats = self._ask(self._client.api.stats, instance, stream=False, one_shot=True) or {}
        memory = stats.get("memory_stats", {})
        cache = memory.get("stats", {})
        return max(0, memory.get("usage", 0) - cache.get("inactive_file", cache.get("total_inactive_file", 0)))

    def exits(self, instance: str, since: float, until: float) -> list[Exit]:
        events = self._ask(
            self._client.events,
            since=f"{since:.9f}", until=f"{until:.9f}", decode=True,
            filters={"container": instance, "type": "container", "event": ["die", "kill", "oom", "start"]},
        )
        return read_exits(self._ask(list, events or []) or [])

    def logs(self, instance: str, since: float) -> list[LogLine]:
        raw = self._ask(
            self._client.api.logs, instance,
            stdout=True, stderr=True, timestamps=True, since=float(since), tail=LOG_LINES,
        )
        return read_log(raw or b"")
