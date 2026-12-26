"""Guard on Kubernetes, with a pretend cluster that answers like kubectl."""

import copy
import json
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.sentinel import __main__ as command
from app.sentinel import kubernetes_connector as kc
from app.sentinel.docker_connector import PlatformUnavailable
from app.sentinel.guard import Guard
from app.sentinel.kubectl import Kubectl, KubectlError
from app.sentinel.kubernetes_actions import KubernetesActions
from app.sentinel.kubernetes_connector import KubernetesConnector, release_id
from app.sentinel.models import ActionFailed, Release
from app.sentinel.store import Store
from tests.test_guard import Inline, saved

T0 = 1_800_000_000.0
APP = "default/shop"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def template(image="shop:good", **notes):
    return {"metadata": {"labels": {"app": "shop"}, "annotations": notes}, "spec": {"containers": [{"name": "app", "image": image}]}}


class Cluster:
    """One Deployment. Pods become ready at once; tests break them afterwards."""
    context = "test"

    def __init__(self):
        self.time, self.sets, self.pods, self.log, self.calls, self.notes = T0, [], [], {}, [], {}
        self.stuck = False
        self.deploy(template())

    def connect(self): pass

    def deploy(self, new):
        self.template = new
        revision = str(max([int(s["metadata"]["annotations"][kc.REVISION]) for s in self.sets], default=0) + 1)
        same = next((s for s in self.sets if s["spec"]["template"] == new), None)
        if same:
            same["metadata"]["annotations"] |= {kc.REUSED: "1", kc.REVISION: revision}
        else:
            same = {"kind": "ReplicaSet", "spec": {"template": copy.deepcopy(new)}, "metadata": {
                "uid": f"rs{len(self.sets)}", "creationTimestamp": iso(self.time), "annotations": {kc.REVISION: revision}, "ownerReferences": [{"uid": "d"}]}}
            self.sets.append(same)
        same["metadata"]["annotations"] |= self.notes  # Kubernetes copies the Deployment's notes to its newest ReplicaSet
        self.pods = [self.pod(f"p{revision}", same["metadata"]["uid"], new)]

    def pod(self, name, owner, new):
        return {"kind": "Pod", "spec": new["spec"], "metadata": {"name": name, "uid": name, "creationTimestamp": iso(self.time), "ownerReferences": [{"uid": owner}]},
                "status": {"conditions": [{"type": "Ready", "status": "True", "lastTransitionTime": iso(self.time)}],
                           "containerStatuses": [{"name": "app", "restartCount": 0, "state": {"running": {"startedAt": iso(self.time)}}}]}}

    def crash(self, code=1, reason="Error", pod=0):
        """Stops and waits to be started again."""
        c = self.pods[pod]["status"]["containerStatuses"][0]
        c["lastState"] = {"terminated": {"finishedAt": iso(self.time), "exitCode": code, "reason": reason}}
        c["state"] = {"waiting": {"reason": "CrashLoopBackOff"}}

    def start(self, pod=0):
        c = self.pods[pod]["status"]["containerStatuses"][0]
        c["restartCount"] += 1
        c["state"] = {"running": {"startedAt": iso(self.time)}}

    def call(self, *args, timeout=15):
        self.calls.append(args)
        deployment = {"metadata": {"uid": "d", "name": "shop", "annotations": self.notes}, "status": {},
                      "spec": {"template": self.template, "selector": {"matchLabels": {"app": "shop"}}}}
        if args[:2] == ("get", "deployment"):
            if args[2] != "shop":
                raise KubectlError('Error from server (NotFound): deployments.apps "x" not found')
            return json.dumps(deployment)
        if args[:2] == ("get", "deployments"):
            return json.dumps({"items": [deployment]})
        if args[0] == "get":
            return json.dumps({"items": self.sets + (self.pods if "pods" in args[1] else [])})
        if args[0] == "logs":
            return self.log.get("previous" if "--previous" in args else "now", "")
        if args[0] == "annotate":
            key, value = args[4].split("=", 1)
            self.notes[key] = value
        if args[:2] == ("rollout", "restart"):
            new = copy.deepcopy(self.template)
            new["metadata"]["annotations"]["kubectl.kubernetes.io/restartedAt"] = iso(self.time)
            self.deploy(new)
        if args[:2] == ("rollout", "undo"):
            wanted = args[-1].split("=")[1]
            old = next(s for s in self.sets if s["metadata"]["annotations"][kc.REVISION] == wanted)
            # as kubectl does: the notes of that time come back too, and newer ones are gone
            self.notes = {k: v for k, v in old["metadata"]["annotations"].items() if k not in (kc.REVISION, kc.REUSED)}
            self.deploy(old["spec"]["template"])
        if args[:2] == ("rollout", "status") and self.stuck:
            raise KubectlError("timed out waiting for the condition")
        return ""


@pytest.fixture
def world(tmp_path, monkeypatch):
    cluster = Cluster()
    connector = KubernetesConnector(cluster)
    monkeypatch.setattr(connector, "now", lambda: cluster.time)
    said = []

    def guard(act=True):
        return Guard(connector, Store(tmp_path), [APP], say=said.append, actions=KubernetesActions(cluster) if act else None, executor=Inline())
    return cluster, connector, guard, said, tmp_path / ".pulse" / "incidents"


def run(cluster, guard, seconds):
    for _ in range(int(seconds // 3)):
        cluster.time += 3
        guard.check_all()


def loop(cluster, guard, times=3):
    for _ in range(times):
        cluster.crash()
        run(cluster, guard, 9)
        cluster.start()
        run(cluster, guard, 3)


def changes(cluster):
    return [c for c in cluster.calls if c[0] not in ("get", "logs") and c[1] != "status"]


def test_a_healthy_app(world):
    cluster, connector, *_ = world
    shot = connector.snapshot(APP)
    assert (shot.running, shot.health, shot.release.image, shot.release.created_at) == (True, "healthy", "shop:good", T0)
    assert connector.snapshot("default/other") is None and connector.labelled_apps() == [APP]


def test_a_crash_is_counted_once_in_every_stage(world):
    cluster, connector, *_ = world

    def new():
        shot = connector.snapshot(APP)
        return len(connector.exits(shot.instance, cluster.time - 3, cluster.time))
    assert new() == 0
    cluster.pods[0]["status"]["containerStatuses"][0]["state"] = {"terminated": {"finishedAt": iso(cluster.time), "exitCode": 1}}
    counts = [new()]
    cluster.crash()
    counts += [new(), new()]
    cluster.start()
    counts.append(new())
    cluster.crash()
    counts.append(new())
    assert counts == [1, 0, 0, 0, 1]


def test_crash_loop_is_rolled_back_and_recovers(world):
    cluster, _, guard, said, folder = world
    g = guard()
    run(cluster, g, 130)
    cluster.deploy(template("shop:bad"))
    cluster.log["previous"] = f"{iso(cluster.time)} TypeError: boom\n{iso(cluster.time)}     at add (/app/cart.js:7:3)\n"
    loop(cluster, g)
    assert cluster.template["spec"]["containers"][0]["image"] == "shop:good"
    run(cluster, g, 130)
    [i] = saved(folder)
    assert (i["kind"], i["status"], i["actions"][0]["action"], i["rolled_back_to"]["image"]) == ("crash_loop", "recovered", "roll_back", "shop:good")
    assert (i["error"]["file"], i["error"]["line"], i["app"]) == ("/app/cart.js", 7, APP)
    assert sorted(c[0:2] for c in changes(cluster)) == [("annotate", "deployment/shop"), ("rollout", "undo")]


def test_a_good_release_is_not_blamed_after_guard_went_back_to_it(world):
    """`kubectl rollout undo` takes back the notes on the Deployment, so Guard's own note was lost."""
    cluster, connector, guard, _, folder = world
    g = guard()
    run(cluster, g, 130)
    cluster.deploy(template("shop:bad"))
    loop(cluster, g)
    run(cluster, g, 130)
    good = connector.snapshot(APP).release
    assert good.image == "shop:good" and good.restored
    loop(cluster, g)  # now it fails too, so the cause is somewhere else
    latest = max(saved(folder), key=lambda i: i["detected_at"])
    assert latest["status"] == "needs_person" and "already went back" in latest["decision"]["reason"]
    assert g.store.standing(APP, good) == "good"


def test_a_rollback_counts_even_if_guard_cannot_leave_its_note(world, monkeypatch):
    cluster, connector, *_ = world
    good = connector.snapshot(APP).release
    cluster.deploy(template("shop:bad"))
    real = cluster.call

    def refuse(*args, **kwargs):
        if args[0] == "annotate":
            raise KubectlError("the server was busy")
        return real(*args, **kwargs)
    monkeypatch.setattr(cluster, "call", refuse)
    said = KubernetesActions(cluster).roll_back(connector.snapshot(APP).instance, good)
    assert cluster.template["spec"]["containers"][0]["image"] == "shop:good"
    assert "Rolled back to shop:good" in said and "the server was busy" in said


def test_a_release_that_goes_live_again_is_new_again(world):
    """Kubernetes reuses the old ReplicaSet, whose age says nothing."""
    cluster, connector, *_ = world
    cluster.time += 5000
    cluster.deploy(template("shop:bad"))
    cluster.time += 5000
    cluster.deploy(template())
    assert connector.snapshot(APP).release.created_at == cluster.time


def test_a_broken_release_is_handled_the_same_the_second_time(world):
    """Its old ReplicaSet is used again. After Guard's restart the release looked newer than its own problem, and was not blamed."""
    cluster, _, guard, _, folder = world
    g = guard()
    run(cluster, g, 130)
    for _ in range(2):
        cluster.deploy(template("shop:bad"))
        for _ in range(2):
            run(cluster, g, 9)
            cluster.pods[0]["status"]["conditions"][0] |= {"status": "False", "lastTransitionTime": iso(cluster.time)}
            run(cluster, g, 15)
        assert cluster.template["spec"]["containers"][0]["image"] == "shop:good"
        run(cluster, g, 30 * 60)
    assert [[a["action"] for a in i["actions"]] for i in saved(folder)] == [["restart", "roll_back"]] * 2


def test_pods_that_were_replaced_do_not_make_an_old_release_new(world):
    cluster, connector, *_ = world
    good = cluster.template
    cluster.deploy(template("shop:bad"))
    cluster.deploy(good)  # goes live again now
    live = connector.snapshot(APP).release.created_at
    cluster.time += 5000
    cluster.pods = [cluster.pod("moved", cluster.sets[0]["metadata"]["uid"], good)]  # e.g. to another computer of the cluster
    assert connector.snapshot(APP).release.created_at == live == T0


def test_watching_changes_nothing(world):
    cluster, _, guard, said, folder = world
    g = guard(act=False)
    run(cluster, g, 130)
    cluster.deploy(template("shop:bad"))
    loop(cluster, g)
    assert changes(cluster) == [] and any("Would roll back to shop:good" in s for s in said)


def test_unready_is_restarted_then_rolled_back(world):
    cluster, connector, guard, _, folder = world
    g = guard()
    run(cluster, g, 130)
    cluster.deploy(template("shop:bad"))
    before = connector.snapshot(APP).release

    def freeze():
        cluster.time += 20
        cluster.pods[0]["status"]["conditions"][0] |= {"status": "False", "lastTransitionTime": iso(cluster.time)}
        run(cluster, g, 15)
    freeze()
    after = connector.snapshot(APP).release
    assert (after.image_id, after.created_at) == (before.image_id, before.created_at)  # restarted: still the same release
    freeze()
    [i] = saved(folder)
    assert [a["action"] for a in i["actions"]] == ["restart", "roll_back"]


def test_out_of_memory_waits_for_kubernetes(world):
    cluster, _, guard, _, folder = world
    g = guard()
    run(cluster, g, 130)
    cluster.crash(137, "OOMKilled")
    run(cluster, g, 3)
    [i] = saved(folder)
    assert (i["kind"], i["decision"]["action"]) == ("out_of_memory", "wait") and changes(cluster) == []


def test_killed_by_a_probe_is_not_out_of_memory(world):
    cluster, connector, *_ = world
    cluster.crash(137, "Error")
    [e] = connector.exits(connector.snapshot(APP).instance, T0 - 5, T0)
    assert not e.out_of_memory


def test_an_image_that_does_not_exist(world):
    cluster, _, guard, _, folder = world
    g = guard()
    run(cluster, g, 130)
    cluster.deploy(template("shop:typo"))
    status = cluster.pods[0]["status"]
    status["conditions"][0]["status"] = "False"
    status["containerStatuses"][0]["state"] = {"waiting": {"reason": "ImagePullBackOff"}}
    run(cluster, g, 6)
    [i] = saved(folder)
    assert i["kind"] == "cannot_start" and "downloaded" in i["title"] and i["actions"][0]["worked"]


def test_one_crash_in_each_copy_is_not_a_loop(world):
    cluster, _, guard, _, folder = world
    g = guard()
    owner = cluster.sets[0]["metadata"]["uid"]
    cluster.pods += [cluster.pod(n, owner, cluster.template) for n in ("b", "c")]
    run(cluster, g, 6)
    for n in range(3):
        cluster.crash(pod=n)
    run(cluster, g, 9)
    assert not folder.exists()


def test_a_newer_release_is_left_alone(world):
    cluster, connector, *_ = world
    old = connector.snapshot(APP)
    cluster.deploy(template("shop:newer"))
    for act in (lambda a: a.restart(old.instance), lambda a: a.roll_back(old.instance, old.release)):
        with pytest.raises(ActionFailed, match="newer release"):
            act(KubernetesActions(cluster))
    assert changes(cluster) == []


def test_a_forgotten_or_stuck_release(world):
    cluster, connector, *_ = world
    good = connector.snapshot(APP).release
    cluster.deploy(template("shop:bad"))
    shot = connector.snapshot(APP)
    with pytest.raises(ActionFailed, match="no longer keeps"):
        KubernetesActions(cluster).roll_back(shot.instance, Release(image_id="template:gone"))
    cluster.stuck = True
    with pytest.raises(ActionFailed, match="did not become ready"):
        KubernetesActions(cluster).roll_back(shot.instance, good)


def test_a_rollback_that_does_not_get_ready_is_no_recovery(world):
    """The earlier release fails too, for example because its database is down. The incident was closed as recovered."""
    cluster, _, guard, _, folder = world
    g = guard()
    run(cluster, g, 130)
    cluster.deploy(template("shop:bad"))
    cluster.stuck = True
    loop(cluster, g)
    loop(cluster, g)
    [i] = saved(folder)
    assert (i["status"], i["rolled_back_to"]["image"], i["actions"][0]["worked"]) == ("needs_person", "shop:good", False)


def test_settings_belong_to_the_release():
    changed = template()
    changed["spec"]["containers"][0]["env"] = [{"name": "A", "value": "1"}]
    assert release_id(changed) != release_id(template())
    assert release_id(template(**{"kubectl.kubernetes.io/restartedAt": "now"})) == release_id(template())


def test_the_cluster_is_fixed_at_the_start(monkeypatch):
    kubectl, asked = Kubectl(), []
    kubectl._program = "kubectl"
    monkeypatch.setattr(kubectl, "_run", lambda args, timeout: asked.append(args) or "minikube\n")
    kubectl.connect()
    kubectl.call("get", "pods")
    assert kubectl.context == "minikube" and asked[-1][0] == "--context=minikube" and len([a for a in asked if a[0] == "config"]) == 1


def test_an_error_is_shown_from_its_beginning():
    """kubectl first writes notes for its developers, which cut the real message in half."""
    kubectl = Kubectl("test")
    kubectl._program = sys.executable
    note = 'E1226 19:33:58 1 memcache.go:265] "Unhandled Error" err="could not get the list: Get https://127.0.0.1:9/api?timeout=15s"'
    real = "Unable to connect to the server: dial tcp 127.0.0.1:9: the target machine refused it."
    with pytest.raises(KubectlError) as e:
        kubectl._run(["-c", f"import sys; sys.exit({chr(10).join([note, note, real])!r})"], 20)
    assert str(e.value) == real


def test_the_clusters_clock_is_the_one_that_counts(monkeypatch):
    """After the laptop had slept, crashes looked like long ago and Guard stayed silent."""
    here, behind = SimpleNamespace(t=T0), SimpleNamespace(seconds=0)
    monkeypatch.setattr(kc, "time", SimpleNamespace(time=lambda: here.t))
    connector = KubernetesConnector(SimpleNamespace(cluster_time=lambda: int(here.t - behind.seconds), connect=lambda: None))
    connector.connect()
    assert connector.now() == T0  # a second more or less is only the rounding of the answer
    here.t, behind.seconds = T0 + 7200, 3600
    assert connector.now() == pytest.approx(T0 + 3600, abs=1)

    def gone():
        raise KubectlError("refused")
    connector.kubectl.cluster_time = gone
    here.t += 600
    assert connector.now() == pytest.approx(T0 + 4200, abs=1)  # what it knew last


def test_the_clusters_clock_is_read_from_its_reply():
    kubectl = Kubectl("test")
    kubectl._program = sys.executable
    said = 'I1226 1 round_trippers.go:632] "Response" status="200 OK" headers=<\n\tDate: Sat, 26 Dec 2026 14:56:49 GMT\n >'
    kubectl._questions = lambda *args, timeout: ["-c", f"import sys; print('v1'); print({said!r}, file=sys.stderr)"]
    assert kubectl.cluster_time() == datetime(2026, 12, 26, 14, 56, 49, tzinfo=timezone.utc).timestamp()
    kubectl._questions = lambda *args, timeout: ["-c", "print('v1')"]
    assert kubectl.cluster_time() is None


def test_no_cluster_is_said_in_words(monkeypatch, capsys):
    def refuse(self):
        raise PlatformUnavailable("no cluster is selected; choose one with --context")
    monkeypatch.setattr(Kubectl, "connect", refuse)
    monkeypatch.setattr("sys.argv", ["guard", "shop", "--on", "kubernetes"])
    assert command.main() == 2 and "no cluster is selected" in capsys.readouterr().out
