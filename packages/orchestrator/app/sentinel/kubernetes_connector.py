"""
Read an app's state from Kubernetes. An app is a Deployment, named namespace/name.

A release is what the Deployment's template says: image, settings and limits.
Kubernetes keeps the earlier ones as ReplicaSets, and can go back to them.
Read-only: what Guard may change is in kubernetes_actions.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Optional

from app.sentinel.docker_connector import CLOCK_CHECK, COMMIT_LABEL, DATABASE_LABEL, LOG_LINES, WATCH_LABEL, PlatformUnavailable, parse_time, read_log
from app.sentinel.kubectl import Kubectl, KubectlError
from app.sentinel.log_errors import LogLine
from app.sentinel.models import Exit, Release, Snapshot

RESTORED = "pulse.guard/restored"  # on a Deployment: the release Guard went back to
REVISION = "deployment.kubernetes.io/revision"
REUSED = "deployment.kubernetes.io/revision-history"  # on a ReplicaSet that went live more than once
CONTAINER = "kubectl.kubernetes.io/default-container"
_NOT_THE_OWNERS = {"kubectl.kubernetes.io/restartedAt"}
UNREADY_FOR = 10    # seconds; shorter is a hiccup
MAX_PODS_READ = 5   # logs of an app with many copies
SAME_CLOCK = 3      # seconds; the cluster tells its time in whole seconds, so less is no real difference
CANNOT_START = {
    "ImagePullBackOff": "its image can't be downloaded",
    "InvalidImageName": "its image has an invalid name",
    "ErrImageNeverPull": "its image is not on the cluster",
    "CreateContainerConfigError": "a setting or secret it needs does not exist",
}


def release_id(template: dict) -> str:
    """The same for the same release, also after a restart, which only adds a time to the template."""
    meta = template.get("metadata") or {}
    own = {
        "labels": {k: v for k, v in (meta.get("labels") or {}).items() if k != "pod-template-hash"},
        "annotations": {k: v for k, v in (meta.get("annotations") or {}).items() if k not in _NOT_THE_OWNERS},
        "spec": template.get("spec"),
    }
    return "template:" + hashlib.sha256(json.dumps(own, sort_keys=True).encode()).hexdigest()[:20]


def _notes(item: dict) -> dict:
    return item["metadata"].get("annotations") or {}


def _created(item: dict) -> float:
    return parse_time(item["metadata"]["creationTimestamp"])


def _revision(item: dict) -> int:
    return int(_notes(item).get(REVISION) or 0)


def owned(items: list[dict], uid: str) -> list[dict]:
    return [i for i in items if any(o.get("uid") == uid for o in i["metadata"].get("ownerReferences") or [])]


def current_set(deployment: dict, sets: list[dict]) -> Optional[dict]:
    """The ReplicaSet of the newest release, or None while Kubernetes is still making it."""
    wanted = release_id(deployment["spec"]["template"])
    newest = max(sets, key=_revision, default=None)
    return newest if newest and release_id(newest["spec"]["template"]) == wanted else None


def live_since(current: dict, sets: list[dict], pods: list[dict]) -> float:
    """When this release went live. A restart makes a new ReplicaSet for the same release."""
    same = release_id(current["spec"]["template"])
    run = []
    for item in sorted(sets, key=_revision, reverse=True):
        if release_id(item["spec"]["template"]) != same:
            break
        run.append(item)
    first_time = [_created(i) for i in run if REUSED not in _notes(i)]
    if first_time:
        return min(first_time)
    # an old ReplicaSet that is used again: its own age says nothing
    return min((_created(p) for p in pods), default=_created(current))


def _statuses(pod: dict) -> list[dict]:
    status = pod.get("status") or {}
    return [*(status.get("initContainerStatuses") or []), *(status.get("containerStatuses") or [])]


def _last_end(container: dict) -> Optional[dict]:
    """How the container last stopped."""
    for state in (container.get("state"), container.get("lastState")):
        ended = (state or {}).get("terminated")
        if ended and ended.get("finishedAt"):
            return ended
    return None


def _crashed(container: dict) -> int:
    """Times it has stopped so far. The last stop is not in Kubernetes' counter until the container runs again."""
    running = "running" in (container.get("state") or {})
    return container.get("restartCount", 0) + (1 if not running and _last_end(container) else 0)


def _condition(item: dict, kind: str) -> dict:
    return next((c for c in (item.get("status") or {}).get("conditions") or [] if c.get("type") == kind), {})


def pod_health(pod: dict, now: float) -> tuple[str, Optional[float]]:
    """(healthy | starting | unhealthy, failing since)"""
    ready = _condition(pod, "Ready")
    if ready.get("status") == "True":
        return "healthy", None
    begun = [c["state"]["running"]["startedAt"] for c in (pod.get("status") or {}).get("containerStatuses") or []
             if ((c.get("state") or {}).get("running") or {}).get("startedAt")]
    if not begun or not ready.get("lastTransitionTime"):
        return "starting", None
    since = parse_time(ready["lastTransitionTime"])
    if since <= max(parse_time(b) for b in begun) + 1:
        return "starting", None  # not ready yet since it was started
    return ("unhealthy", since) if now - since >= UNREADY_FOR else ("starting", None)


def _cannot_start(deployment: dict, pods: list[dict]) -> str:
    for pod in pods:
        for container in _statuses(pod):
            reason = ((container.get("state") or {}).get("waiting") or {}).get("reason", "")
            if reason in CANNOT_START:
                return CANNOT_START[reason]
    if _condition(deployment, "Progressing").get("reason") == "ProgressDeadlineExceeded":
        return "it did not become ready in time"
    return ""


class KubernetesConnector:
    name = "kubernetes"

    def __init__(self, kubectl: Kubectl, namespace: str = "default") -> None:
        self.kubectl = kubectl
        self.namespace = namespace
        self._pods: dict[str, list[dict]] = {}              # instance -> its pods, from the last look
        self._stops: dict[tuple[str, str], int] = {}        # (pod, container) -> stops already reported
        self._ended_logs: dict[tuple[str, str, int], list[LogLine]] = {}
        self._offset = self._clock_checked = 0.0
        self._live: dict[str, tuple[str, float]] = {}       # app -> (its release, live since)

    def full_name(self, app: str) -> str:
        return app if "/" in app else f"{self.namespace}/{app}"

    def connect(self) -> None:
        self.kubectl.connect()
        self._check_clock()

    def now(self) -> float:
        """By the cluster's clock, because it says when things happened."""
        if not 0 <= time.time() - self._clock_checked < CLOCK_CHECK:
            self._check_clock()
        return time.time() + self._offset

    def _check_clock(self) -> None:
        self._clock_checked = asked = time.time()
        try:
            theirs = self.kubectl.cluster_time()
        except KubectlError:
            return  # out of reach: the next question says so
        if theirs is not None:
            difference = theirs + 0.5 - (asked + time.time()) / 2
            self._offset = difference if abs(difference) > SAME_CLOCK else 0.0

    def _get(self, *args: str) -> Optional[dict]:
        try:
            return json.loads(self.kubectl.call("get", *args, "-o", "json"))
        except KubectlError as e:
            if e.not_found:
                return None
            raise PlatformUnavailable(str(e)) from e

    def labelled_apps(self) -> list[str]:
        found = self._get("deployments", "-n", self.namespace, "-l", f"{WATCH_LABEL}=true") or {}
        return sorted(f"{self.namespace}/{d['metadata']['name']}" for d in found.get("items", []))

    def snapshot(self, app: str) -> Optional[Snapshot]:
        namespace, name = app.split("/", 1)
        deployment = self._get("deployment", name, "-n", namespace)
        if deployment is None:
            return None
        labels = deployment["spec"]["selector"].get("matchLabels") or {}
        found = self._get("replicasets,pods", "-n", namespace, "-l", ",".join(f"{k}={v}" for k, v in labels.items())) or {"items": []}
        sets = owned([i for i in found["items"] if i["kind"] == "ReplicaSet"], deployment["metadata"]["uid"])
        current = current_set(deployment, sets)
        if current is None:
            return None
        pods = [p for p in owned([i for i in found["items"] if i["kind"] == "Pod"], current["metadata"]["uid"])
                if not p["metadata"].get("deletionTimestamp")]
        instance = f"{app}@{current['metadata']['uid']}"
        self._pods = {k: v for k, v in self._pods.items() if not k.startswith(f"{app}@")} | {instance: pods}

        now = self.now()
        template = current["spec"]["template"]
        notes = (template.get("metadata") or {}).get("annotations") or {}
        identity = release_id(template)
        health = [pod_health(p, now) for p in pods]
        states = {h for h, _ in health}
        running = bool(pods) and all("running" in (c.get("state") or {}) for p in pods for c in (p.get("status") or {}).get("containerStatuses") or [{}])
        return Snapshot(
            app=app,
            instance=instance,
            release=Release(
                image_id=identity,
                image=self._main(template["spec"]["containers"], notes)["image"],
                commit=notes.get(COMMIT_LABEL),
                restored=_notes(deployment).get(RESTORED) == identity,
                database_change=notes.get(DATABASE_LABEL) == "true",
                created_at=self._remember(app, f"{deployment['metadata']['uid']} {identity}", live_since(current, sets, pods)),
            ),
            running=running,
            restarting=not running,  # Kubernetes starts a stopped container again, always
            cannot_start=_cannot_start(deployment, pods) if not running or "healthy" not in states else "",
            health=next((s for s in ("unhealthy", "starting", "healthy") if s in states), "none"),
            failing_since=min((since for _, since in health if since), default=None),
        )

    def _remember(self, app: str, release: str, since: float) -> float:
        """A release that went live a second time looks newer after a restart, or when its pods move. Guard has seen it before."""
        known = self._live.get(app)
        if known and known[0] == release:
            since = min(since, known[1])
        self._live[app] = (release, since)
        return since

    @staticmethod
    def _main(containers: list[dict], notes: dict) -> dict:
        """The app's own container, not a helper next to it."""
        return next((c for c in containers if c["name"] == notes.get(CONTAINER)), containers[0])

    def exits(self, instance: str, since: float, until: float) -> list[Exit]:
        """Kubernetes keeps a counter and only the last stop, so count what is new since the last look."""
        exits: list[Exit] = []
        for pod in self._pods.get(instance, []):
            uid = pod["metadata"]["uid"]
            for container in _statuses(pod):
                key, total, ended = (uid, container["name"]), _crashed(container), _last_end(container)
                seen = self._stops.get(key)
                self._stops[key] = max(total, seen or 0)
                if not ended or (container in ((pod.get("status") or {}).get("initContainerStatuses") or []) and not ended.get("exitCode")):
                    continue  # never stopped, or a preparation step that ended well
                at = parse_time(ended["finishedAt"])
                if seen is None:
                    looping = ((container.get("state") or {}).get("waiting") or {}).get("reason") == "CrashLoopBackOff"
                    new = 0 if at < since - 1 else total if looping else 1
                else:
                    new = total - seen
                exits += [Exit(at=at, code=ended.get("exitCode", 0), out_of_memory=ended.get("reason") == "OOMKilled", source=uid)] * max(0, new)
        return sorted(exits, key=lambda e: e.at)

    def logs(self, instance: str, since: float) -> list[LogLine]:
        """One pod after the other, so that stack traces stay whole. The troubled ones last."""
        namespace = instance.split("/", 1)[0]
        pods = sorted(self._pods.get(instance, []), key=lambda p: sum(_crashed(c) for c in _statuses(p)))[-MAX_PODS_READ:]
        lines: list[LogLine] = []
        for pod in pods:
            crashed = [c for c in _statuses(pod) if _crashed(c) and _last_end(c) and _last_end(c).get("exitCode")]
            main = self._main(pod["spec"]["containers"], _notes(pod))["name"]
            container = next((c for c in crashed if c["name"] == main), crashed[0] if crashed else {"name": main})
            if container.get("restartCount") and "terminated" in (container.get("lastState") or {}):
                lines += self._ended(namespace, pod, container)
            lines += self._read(namespace, pod["metadata"]["name"], container["name"], since)
        return [line for line in lines if line[0] >= since]

    def _ended(self, namespace: str, pod: dict, container: dict) -> list[LogLine]:
        """What the container said before its last stop, where the reason of a crash is. It never changes: ask once."""
        key = (pod["metadata"]["uid"], container["name"], container["restartCount"])
        if key not in self._ended_logs:
            self._ended_logs = {k: v for k, v in list(self._ended_logs.items())[-50:]}
            self._ended_logs[key] = self._read(namespace, pod["metadata"]["name"], container["name"], None)
        return self._ended_logs[key]

    def _read(self, namespace: str, pod: str, container: str, since: Optional[float]) -> list[LogLine]:
        when = "--previous" if since is None else f"--since-time={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(since))}"
        try:
            return read_log(self.kubectl.call("logs", pod, "-n", namespace, "-c", container, "--timestamps", f"--tail={LOG_LINES}", when).encode())
        except KubectlError:
            return []  # the pod is starting or going away; the next look tells more
