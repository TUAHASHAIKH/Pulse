"""
The only two ways Guard can change an app on Kubernetes: restart it, or go back
to an earlier release. Both use Kubernetes' own rollout, which starts the new
copies before it stops the old ones. Loaded only when the owner allows actions.
"""

from __future__ import annotations

import json

from app.sentinel.kubectl import Kubectl, KubectlError
from app.sentinel.kubernetes_connector import RESTORED, _revision, current_set, owned, release_id
from app.sentinel.models import ActionFailed, Release

READY_SECONDS = 120  # for the copies to become ready


class KubernetesActions:
    def __init__(self, kubectl: Kubectl) -> None:
        self._kubectl = kubectl

    def _look(self, instance: str) -> tuple[str, str, list[dict]]:
        """(namespace, deployment, its releases), if the app is still as it was when Guard decided."""
        app, uid = instance.rsplit("@", 1)
        namespace, name = app.split("/", 1)
        try:
            deployment = json.loads(self._kubectl.call("get", "deployment", name, "-n", namespace, "-o", "json"))
            everything = json.loads(self._kubectl.call("get", "replicasets", "-n", namespace, "-o", "json"))["items"]
        except (KubectlError, ValueError, KeyError) as e:  # also an answer that can't be read
            raise ActionFailed(f"Nothing was changed: {e}") from e
        sets = owned(everything, deployment["metadata"]["uid"])
        current = current_set(deployment, sets)
        if current is None or current["metadata"]["uid"] != uid:
            raise ActionFailed("Nothing was changed: someone deployed a newer release in the meantime")
        return namespace, name, sets

    def _wait(self, namespace: str, name: str) -> None:
        self._kubectl.call("rollout", "status", f"deployment/{name}", "-n", namespace, f"--timeout={READY_SECONDS}s", timeout=READY_SECONDS + 10)

    def restart(self, instance: str) -> str:
        namespace, name, _ = self._look(instance)
        try:
            self._kubectl.call("rollout", "restart", f"deployment/{name}", "-n", namespace)
        except KubectlError as e:
            raise ActionFailed(f"Kubernetes could not restart it: {e}") from e
        try:
            self._wait(namespace, name)
        except KubectlError:
            return "Restarted the app, but it is not ready yet"  # what Guard sees next decides
        return "Restarted the app"

    def roll_back(self, instance: str, target: Release) -> str:
        namespace, name, sets = self._look(instance)
        matches = [s for s in sets if release_id(s["spec"]["template"]) == target.image_id]
        if not matches:
            raise ActionFailed("Nothing was changed: Kubernetes no longer keeps that release")
        revision = max(_revision(s) for s in matches)
        try:
            self._kubectl.call("rollout", "undo", f"deployment/{name}", "-n", namespace, f"--to-revision={revision}")
        except KubectlError as e:
            raise ActionFailed(f"Kubernetes could not roll it back: {e}") from e
        what, problem = target.image or f"revision {revision}", ""
        try:
            # only now: the undo also takes back the notes on the Deployment
            self._kubectl.call("annotate", f"deployment/{name}", "-n", namespace, f"{RESTORED}={target.image_id}", "--overwrite")
        except KubectlError as e:
            problem = f". Guard could not note on it that it did this: {e}"
        try:
            self._wait(namespace, name)
        except KubectlError as e:
            raise ActionFailed(f"It was rolled back to {what}, but that did not become ready: {e}", rolled_back=True) from e
        return f"Rolled back to {what}. Kubernetes keeps the broken release in its history{problem}"
