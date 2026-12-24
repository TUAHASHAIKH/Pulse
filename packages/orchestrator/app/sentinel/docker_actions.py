"""
The only two ways Guard can change an app in Docker: restart it, or replace it
with an earlier release. Loaded only when the owner allows actions.

Nothing of the owner's is deleted. After a rollback the broken container is kept
next to the new one, stopped and renamed. If the earlier release can't start,
the container that was running before is put back.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from app.sentinel.docker_connector import RESTORED_LABEL, SET_ASIDE
from app.sentinel.models import Release

STOP_SECONDS = 10  # time an app gets to finish its work before it is stopped


class ActionFailed(Exception):
    """The action could not be carried out. The message says what state the app is in."""


def _without_image_defaults(config: dict, image: dict) -> dict:
    """
    The settings the owner chose. Docker mixes them with the image's own
    (start command, variables, labels); those must come from the other release.
    """
    own = {k: v for k, v in config.items() if k not in ("Image", "MacAddress") and v is not None}
    own["Env"] = [e for e in config.get("Env") or [] if e not in (image.get("Env") or [])]
    defaults = image.get("Labels") or {}
    own["Labels"] = {k: v for k, v in (config.get("Labels") or {}).items() if defaults.get(k) != v}
    for key in ("User", "WorkingDir", "Healthcheck", "ExposedPorts", "Volumes", "StopSignal", "Shell"):
        if key in own and own[key] == image.get(key):
            del own[key]
    if own.get("Entrypoint") == image.get("Entrypoint"):  # with its own entrypoint, the command belongs to it
        own.pop("Entrypoint", None)
        if own.get("Cmd") == image.get("Cmd"):
            own.pop("Cmd", None)
    return own


def _unnamed_volumes(info: dict) -> list[str]:
    """Volumes Docker created by itself. Without naming them, a new container would start with empty ones."""
    host = info["HostConfig"]
    named = {b.split(":")[1] for b in host.get("Binds") or [] if ":" in b}
    named |= {m.get("Target") for m in host.get("Mounts") or []}
    return [
        f"{m['Name']}:{m['Destination']}"
        for m in info.get("Mounts") or []
        if m.get("Type") == "volume" and m.get("Destination") not in named
    ]


def _networks(info: dict) -> dict[str, dict]:
    short_id = info["Id"][:12]
    return {
        name: {
            "Aliases": [a for a in net.get("Aliases") or [] if a != short_id],
            "Links": net.get("Links"),
            "IPAMConfig": net.get("IPAMConfig"),
        }
        for name, net in (info.get("NetworkSettings", {}).get("Networks") or {}).items()
    }


def replacement(info: dict, image: dict, target: str) -> tuple[dict, dict[str, dict]]:
    """(settings for the new container, networks to join after it is created)."""
    config = _without_image_defaults(info["Config"], image)
    if info["Id"].startswith(config.get("Hostname") or "-"):
        config.pop("Hostname", None)  # Docker's default: the id of the old container
    config["Image"] = target
    config["Labels"][RESTORED_LABEL] = "true"
    host = dict(info["HostConfig"])
    host["Binds"] = [*(host.get("Binds") or []), *_unnamed_volumes(info)]
    config["HostConfig"] = host

    networks = _networks(info)
    mode = host.get("NetworkMode") or "default"
    first = "bridge" if mode == "default" else mode
    config["NetworkingConfig"] = {"EndpointsConfig": {}}
    if first in networks:
        own = networks.pop(first)
        if first != "bridge":  # the default network allows no aliases
            config["NetworkingConfig"]["EndpointsConfig"][first] = own
    return config, networks


class DockerActions:
    def __init__(self, client: Any = None) -> None:
        self._client = client

    def _api(self) -> Any:
        if self._client is None:
            import docker
            self._client = docker.from_env(timeout=60)
        return self._client.api

    def restart(self, instance: str) -> str:
        try:
            self._api().restart(instance, timeout=STOP_SECONDS)
        except Exception as e:
            raise ActionFailed(f"Docker could not restart it: {_short(e)}") from e
        return "Restarted the app"

    def roll_back(self, instance: str, target: Release) -> str:
        api = self._api()
        try:
            info = api.inspect_container(instance)
            image = api.inspect_image(info["Image"])["Config"] or {}
            reference = self._reference(target)
        except Exception as e:
            raise ActionFailed(f"Nothing was changed: {_short(e)}") from e
        if info["HostConfig"].get("AutoRemove"):
            raise ActionFailed("Nothing was changed: this container deletes itself when it stops (--rm), so it could not be put back")

        name = info["Name"].lstrip("/")
        aside = f"{name}{SET_ASIDE}{datetime.now():%Y%m%d-%H%M%S}"
        config, networks = replacement(info, image, reference)
        created: Optional[str] = None
        moved = False
        try:
            # everything that can fail early happens while the app is still in place
            created = api.create_container_from_config(config, f"{aside}-new")["Id"]
            for network, own in networks.items():
                api.connect_container_to_network(
                    created, network, aliases=own["Aliases"] or None, links=None,
                    ipv4_address=(own["IPAMConfig"] or {}).get("IPv4Address"),
                )
            moved = True
            api.update_container(instance, restart_policy={"Name": "no"})  # it must not come back by itself
            api.stop(instance, timeout=STOP_SECONDS)
            api.rename(instance, aside)
            api.rename(created, name)
            api.start(created)
        except BaseException as e:  # also when Guard is stopped halfway
            outcome = self._undo(info, name, created, moved)
            if not isinstance(e, Exception):
                raise
            raise ActionFailed(f"{outcome}: {_short(e)}") from e
        return f"Rolled back to {target.image or reference}. The broken container is kept, stopped, as {aside}"

    def _reference(self, target: Release) -> str:
        """The release by name if the name still means that release, else by its id."""
        api = self._api()
        api.inspect_image(target.image_id)  # raises when the image is gone
        try:
            if target.image and api.inspect_image(target.image)["Id"] == target.image_id:
                return target.image
        except Exception:
            pass
        return target.image_id

    def _undo(self, info: dict, name: str, created: Optional[str], moved: bool) -> str:
        api, instance = self._api(), info["Id"]
        problems = []

        def attempt(call, *args, **kwargs) -> None:
            try:
                call(*args, **kwargs)
            except Exception as e:
                problems.append(_short(e))

        if created:  # Guard's own container, which never served anyone
            attempt(api.remove_container, created, force=True)
        if not moved:
            return "Nothing was changed"
        problems.clear()
        try:
            if api.inspect_container(instance)["Name"].lstrip("/") != name:
                attempt(api.rename, instance, name)
        except Exception as e:
            problems.append(_short(e))
        policy = info["HostConfig"].get("RestartPolicy") or {}
        if policy.get("Name"):
            attempt(api.update_container, instance, restart_policy=policy)
        attempt(api.start, instance)
        if problems:
            return f"The app may be down, and could not be put back ({problems[0]})"
        return "The app was put back as it was"


def _short(error: Exception) -> str:
    return str(getattr(error, "explanation", None) or error).strip()[:300]
