"""Restarting and rolling back in Docker. The last tests need Docker: PULSE_DOCKER_TESTS=1."""

import os
import uuid

import pytest

from app.sentinel.docker_actions import ActionFailed, DockerActions, replacement
from app.sentinel.docker_connector import RESTORED_LABEL, SET_ASIDE, DockerConnector
from app.sentinel.models import Release

IMAGE = {"Env": ["PATH=/bin", "MODE=new"], "Cmd": ["new"], "Entrypoint": ["run"], "Labels": {"rev": "2"}, "User": "node", "WorkingDir": "/app"}


def container(**config):
    return {
        "Id": "abc123def456789",
        "Name": "/shop",
        "Image": "sha-new",
        "Config": {**IMAGE, "Env": [*IMAGE["Env"], "KEY=mine"], "Labels": {"rev": "2", "team": "x"}, "Hostname": "abc123def456", "Image": "shop:2", **config},
        "HostConfig": {"NetworkMode": "default", "Binds": ["data:/data"], "RestartPolicy": {"Name": "always"}},
        "Mounts": [
            {"Type": "volume", "Name": "data", "Destination": "/data"},
            {"Type": "volume", "Name": "f00d", "Destination": "/cache"},
        ],
        "NetworkSettings": {"Networks": {"bridge": {}}},
    }


# ─── The new container's settings ───


def test_the_owners_settings_stay_and_the_images_do_not():
    config, _ = replacement(container(), IMAGE, "shop:1")
    assert config["Image"] == "shop:1"
    assert config["Env"] == ["KEY=mine"]
    assert config["Labels"] == {"team": "x", RESTORED_LABEL: "true"}
    assert not {"Cmd", "Entrypoint", "User", "WorkingDir", "Hostname"} & config.keys()
    assert config["HostConfig"]["RestartPolicy"] == {"Name": "always"}


def test_a_command_the_owner_chose_is_kept():
    assert replacement(container(Cmd=["mine"]), IMAGE, "x")[0]["Cmd"] == ["mine"]
    config, _ = replacement(container(Entrypoint=["sh"], Cmd=["new"], Hostname="web"), IMAGE, "x")
    assert (config["Entrypoint"], config["Cmd"], config["Hostname"]) == (["sh"], ["new"], "web")


def test_unnamed_volumes_keep_their_data():
    assert replacement(container(), IMAGE, "x")[0]["HostConfig"]["Binds"] == ["data:/data", "f00d:/cache"]


def test_networks():
    info = container()
    info["HostConfig"]["NetworkMode"] = "front"
    info["NetworkSettings"]["Networks"] = {"front": {"Aliases": ["web", "abc123def456"]}, "back": {"Aliases": ["db"]}}
    config, others = replacement(info, IMAGE, "x")
    assert config["NetworkingConfig"]["EndpointsConfig"]["front"]["Aliases"] == ["web"]
    assert others["back"]["Aliases"] == ["db"]


# ─── When something goes wrong ───


class FakeApi:
    def __init__(self, info, fail_at=""):
        self.info, self.fail_at, self.calls = info, fail_at, []

    def inspect_container(self, _):
        return self.info

    def inspect_image(self, ref):
        if ref == "gone":
            raise RuntimeError("no such image")
        return {"Id": {"shop:1": "sha-old"}.get(ref, ref), "Config": IMAGE}

    def create_container_from_config(self, config, name):
        self._do("create", name)
        return {"Id": "new"}

    def _do(self, what, *args):
        self.calls.append((what, *args))
        if what == self.fail_at and args[0] != self.info["Id"]:
            raise RuntimeError("broken")

    def __getattr__(self, what):
        return lambda *args, **kwargs: self._do(what, *args)


def actions(info=None, fail_at=""):
    api = FakeApi(info or container(), fail_at)
    return DockerActions(type("Client", (), {"api": api})()), api


OLD = Release(image_id="sha-old", image="shop:1")


def test_the_new_container_is_ready_before_the_old_one_stops():
    act, api = actions()
    assert "Rolled back to shop:1" in act.roll_back("abc123def456789", OLD)
    names = [c[0] for c in api.calls]
    assert names == ["create", "update_container", "stop", "rename", "rename", "start"]
    assert "remove_container" not in names


def test_if_the_old_release_cannot_start_the_app_is_put_back():
    act, api = actions(fail_at="start")
    with pytest.raises(ActionFailed, match="put back as it was: broken"):
        act.roll_back("abc123def456789", OLD)
    assert ("remove_container", "new") in api.calls            # only Guard's own container
    assert api.calls[-1] == ("start", "abc123def456789")


@pytest.mark.parametrize("target,change", [
    (Release(image_id="gone"), {}),
    (OLD, {"AutoRemove": True}),
])
def test_refuses_before_touching_anything(target, change):
    info = container()
    info["HostConfig"].update(change)
    act, api = actions(info)
    with pytest.raises(ActionFailed, match="Nothing was changed"):
        act.roll_back("abc123def456789", target)
    assert api.calls == []


def test_a_failed_create_changes_nothing():
    act, api = actions(fail_at="create")
    with pytest.raises(ActionFailed, match="Nothing was changed"):
        act.roll_back("abc123def456789", OLD)
    assert [c[0] for c in api.calls] == ["create"]


# ─── Real Docker ───


@pytest.fixture
def lab():
    if not os.environ.get("PULSE_DOCKER_TESTS"):
        pytest.skip("set PULSE_DOCKER_TESTS=1 to run")
    import io

    import docker
    client, tag = docker.from_env(), f"pulse-guard-test-{uuid.uuid4().hex[:8]}"

    def image(version, command):
        text = f'FROM node:20-alpine\nENV VERSION={version}\nVOLUME /cache\nSTOPSIGNAL SIGKILL\n{command}\n'
        built, _ = client.images.build(fileobj=io.BytesIO(text.encode()), tag=f"{tag}:{version}", rm=True)
        return Release(image_id=built.id, image=f"{tag}:{version}")

    networks = [client.networks.create(f"{tag}-{n}") for n in ("front", "back")]
    yield client, tag, image, networks
    for c in client.containers.list(all=True):
        if c.name.startswith(tag):
            c.remove(force=True, v=True)
    for n in networks:
        n.remove()
    client.volumes.get(f"{tag}-data").remove()
    for i in client.images.list(name=tag):
        client.images.remove(i.id, force=True)


def test_rollback_on_real_docker(lab):
    client, tag, image, (front, back) = lab
    one = image(1, 'CMD ["sleep", "1000"]')
    two = image(2, 'CMD ["sleep", "2000"]')
    broken = image(3, 'ENTRYPOINT ["/does-not-exist"]')
    app = client.containers.run(
        two.image, name=tag, detach=True, network=front.name, environment={"KEY": "mine"}, labels={"pulse.guard": "true"},
        volumes={f"{tag}-data": {"bind": "/data", "mode": "rw"}}, restart_policy={"Name": "always"}, mem_limit="64m",
    )
    back.connect(app, aliases=["shop-api"])
    assert app.exec_run(["sh", "-c", "echo a > /data/x; echo b > /cache/y"]).exit_code == 0
    act = DockerActions(client)

    # a release that can't start: the app must be back as it was
    with pytest.raises(ActionFailed, match="put back as it was"):
        act.roll_back(app.id, broken)
    app.reload()
    assert (app.name, app.status) == (tag, "running")
    assert app.attrs["HostConfig"]["RestartPolicy"]["Name"] == "always"
    assert [c.name for c in client.containers.list(all=True) if c.name.startswith(tag)] == [tag]

    act.roll_back(app.id, one)
    new = client.containers.get(tag)
    assert new.id != app.id and new.status == "running" and new.image.id == one.image_id
    assert new.attrs["Config"]["Cmd"] == ["sleep", "1000"]
    environment = new.attrs["Config"]["Env"]
    assert "KEY=mine" in environment and "VERSION=1" in environment and "VERSION=2" not in environment
    assert new.exec_run(["cat", "/data/x", "/cache/y"]).output == b"a\nb\n"
    joined = new.attrs["NetworkSettings"]["Networks"]
    assert set(joined) == {front.name, back.name} and "shop-api" in joined[back.name]["Aliases"]
    assert new.attrs["HostConfig"]["Memory"] == 64 * 1024 * 1024
    assert new.attrs["HostConfig"]["RestartPolicy"]["Name"] == "always"

    app.reload()  # the replaced container is kept, stopped, and no longer watched
    assert SET_ASIDE in app.name and app.status == "exited"
    connector = DockerConnector(client)
    connector.connect()
    watched = [n for n in connector.labelled_apps() if n.startswith(tag)]
    assert watched == [tag] and connector.snapshot(tag).release.restored


def test_docker_that_can_not_be_reached_changes_nothing(monkeypatch):
    import docker

    def gone(**_):
        raise RuntimeError("Docker is not running")

    monkeypatch.setattr(docker, "from_env", gone)
    for call in (lambda: DockerActions().roll_back("abc", OLD), lambda: DockerActions().restart("abc")):
        with pytest.raises(ActionFailed, match="not running"):
            call()
