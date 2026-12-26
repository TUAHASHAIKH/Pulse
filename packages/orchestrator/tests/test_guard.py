"""Pulse Guard, on made-up data: no Docker needed."""

import json
import subprocess
import sys
from concurrent.futures import Executor, Future
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.sentinel import docker_connector
from app.sentinel.detector import AppHistory
from app.sentinel.docker_connector import DockerConnector, PlatformUnavailable, failing_since, parse_time, read_exits, read_log
from app.sentinel.guard import Guard
from app.sentinel.log_errors import find_errors, is_missing_setting
from app.sentinel.models import Action, ActionFailed, Exit, Kind, LogError, Problem, Release, Snapshot
from app.sentinel.rules import after_failure, decide
from app.sentinel.store import Store
from app.validation.secret_scrub import scrub_log

MB = 1024 * 1024
T0 = 1_800_000_000.0

NODE_CRASH = """/app/todos.js:27
for (const title of defaults.tasks.titles) add({ title });
                                   ^

TypeError: Cannot read properties of undefined (reading 'titles')
    at Object.<anonymous> (/app/todos.js:27:36)
    at Module._compile (node:internal/modules/cjs/loader:1554:14)

Node.js v20.19.0"""

PYTHON_CRASH = """ERROR:app:request failed
Traceback (most recent call last):
  File "/usr/local/lib/python3.11/site-packages/flask/app.py", line 880, in full_dispatch_request
    rv = self.dispatch_request()
  File "/srv/shop/cart.py", line 42, in total
    return sum(i["price"] for i in items)
  File "/usr/local/lib/python3.11/site-packages/x.py", line 1, in y
    raise KeyError
KeyError: 'price'"""


def lines(text, at=T0):
    return [(at, line) for line in text.splitlines()]


def snap(instance="c1", image="img-bad", created=T0, **kw):
    return Snapshot(app="shop", instance=instance, release=Release(image_id=image, image=image, created_at=created), **kw)


def error(at, message="boom 1", file="/app/a.js", line=3):
    return LogError(at=at, type="TypeError", message=message, file=file, line=line)


# ─── Reading logs ───


def test_node_error_points_at_the_apps_own_code():
    [e] = find_errors(lines(NODE_CRASH))
    assert (e.type, e.file, e.line) == ("TypeError", "/app/todos.js", 27)


def test_node_error_without_a_function_name():
    [e] = find_errors(lines("Error: x\n    at node_modules/a.js\n    at /app/node_modules/b/i.js:1:2\n    at async /app/s.js:9:1"))
    assert e.message == "x"


def test_python_error_skips_library_frames_and_counts_once():
    [e] = find_errors(lines(PYTHON_CRASH))
    assert (e.type, e.message, e.file, e.line) == ("KeyError", "'price'", "/srv/shop/cart.py", 42)


def test_ordinary_lines_are_not_errors():
    text = "INFO retrying after TimeoutError: slow\nGET /errors 200\n0 errors found\nWARN Error: ignored"
    assert find_errors(lines(text)) == []


def test_ids_do_not_make_an_error_look_new():
    assert error(T0, "task 12 gone").signature == error(T0, "task 99 gone").signature
    assert error(T0, line=3).signature != error(T0, line=4).signature


@pytest.mark.parametrize("message,missing", [
    ("Missing required environment variable: REMINDER_URL", True),
    ("DATABASE_URL environment variable is not set", True),
    ("Cannot read properties of undefined (reading 'titles')", False),
    ("title is required", False),
])
def test_missing_settings(message, missing):
    assert is_missing_setting(LogError(at=T0, message=message)) is missing


def test_python_missing_variable():
    assert is_missing_setting(LogError(at=T0, type="KeyError", message="'DATABASE_URL'"))
    assert not is_missing_setting(LogError(at=T0, type="KeyError", message="'price'"))


# ─── Reading Docker ───


def event(action, at=T0, code=None):
    return {"Action": action, "timeNano": int(at * 1e9), "Actor": {"Attributes": {"exitCode": str(code)} if code is not None else {}}}


def test_a_requested_stop_is_not_a_crash():
    assert read_exits([event("kill"), event("die", code=143)]) == []


def test_a_crash_after_a_requested_restart_counts():
    exits = read_exits([event("kill"), event("die", code=0), event("start"), event("die", code=1)])
    assert [e.code for e in exits] == [1]


def test_out_of_memory():
    assert read_exits([event("oom"), event("die", code=1)])[0].out_of_memory
    assert read_exits([event("die", code=137)])[0].out_of_memory


def test_docker_times():
    assert parse_time("2026-12-25T10:00:00.123456789Z") == pytest.approx(parse_time("2026-12-25T10:00:00Z") + 0.123456789)
    assert read_log(b"2026-12-25T10:00:00.5Z hello there\nnot a log line\n")[0][1] == "hello there"


def test_when_the_health_check_began_to_fail():
    def check(second, code):
        return {"Start": f"2026-12-25T10:00:{second:02}.5+05:00", "ExitCode": code}
    since = failing_since({"Log": [check(1, 0), check(6, 1), check(11, 1)]})
    assert since == pytest.approx(parse_time("2026-12-25T05:00:06.5Z"))
    assert failing_since({"Log": [check(1, 1), check(6, 0)]}) is None and failing_since({}) is None


def test_docker_not_running():
    class Dead:
        def info(self):
            raise ConnectionError("no docker")
    with pytest.raises(PlatformUnavailable):
        DockerConnector(Dead()).connect()


def test_dockers_clock_is_compared_again_after_the_laptop_slept(monkeypatch):
    here, behind = SimpleNamespace(t=T0), SimpleNamespace(seconds=0)
    monkeypatch.setattr(docker_connector, "time", SimpleNamespace(time=lambda: here.t))

    class Client:
        def info(self):
            return {"SystemTime": datetime.fromtimestamp(here.t - behind.seconds, timezone.utc).isoformat()}
    connector = DockerConnector(Client())
    connector.connect()
    assert connector.now() == pytest.approx(T0)
    here.t, behind.seconds = T0 + 7200, 3600
    assert connector.now() == pytest.approx(T0 + 3600)
    Client.info = lambda self: {}["no answer"]
    here.t += 600
    assert connector.now() == pytest.approx(T0 + 4200)  # what it knew last


@pytest.mark.parametrize("status,unreachable", [(409, False), (404, False), (500, True)])
def test_a_container_being_replaced_does_not_mean_docker_is_down(status, unreachable):
    import docker
    import requests
    response = requests.Response()
    response.status_code = status

    class Client:
        class api:
            @staticmethod
            def logs(*args, **kwargs):
                raise docker.errors.create_api_error_from_http_exception(requests.HTTPError("x", response=response))

    response._content = b'{"message": "x"}'
    if unreachable:
        with pytest.raises(PlatformUnavailable):
            DockerConnector(Client()).logs("c1", T0)
    else:
        assert DockerConnector(Client()).logs("c1", T0) == []


# ─── Noticing problems ───


def test_three_crashes_are_a_loop_and_two_are_not():
    crashes = [Exit(at=T0 + i, code=1) for i in range(3)]
    assert AppHistory().observe(T0 + 3, snap(), crashes[:2], []) is None
    problem = AppHistory().observe(T0 + 3, snap(running=False), crashes, [error(T0 + 2)])
    assert problem.kind == Kind.CRASH_LOOP and problem.error.file == "/app/a.js"


def test_an_old_crash_loop_is_over():
    history = AppHistory()
    history.observe(T0, snap(), [Exit(at=T0 + i) for i in range(3)], [])
    assert history.observe(T0 + 120, snap(), [], []) is None


def test_missing_setting_beats_crash_loop():
    e = LogError(at=T0, message="Missing required environment variable: X_URL")
    assert AppHistory().observe(T0 + 3, snap(running=False), [Exit(at=T0 + i) for i in range(3)], [e]).kind == Kind.BAD_CONFIG


def test_stopped_for_good():
    history = AppHistory()
    assert history.observe(T0 + 1, snap(running=False), [Exit(at=T0, code=2)], []) is None  # may still restart
    assert history.observe(T0 + 6, snap(running=False), [], []).kind == Kind.STOPPED


def test_same_error_five_times_in_a_minute():
    assert AppHistory().observe(T0 + 5, snap(), [], [error(T0 + i, f"task {i}") for i in range(4)]) is None
    assert AppHistory().observe(T0 + 5, snap(), [], [error(T0 + i, f"task {i}") for i in range(5)]).kind == Kind.REPEATED_ERROR
    assert AppHistory().observe(T0 + 5, snap(), [], [error(T0, line=i) for i in range(5)]) is None  # five different ones


def feed_memory(values, limit=128 * MB, step=3):
    history, found = AppHistory(), None
    for i, value in enumerate(values):
        found = history.observe(T0 + i * step, snap(memory=int(value * MB), memory_limit=limit), [], []) or found
    return found


def test_memory_that_only_climbs_is_a_leak():
    assert feed_memory([20 + 3 * i for i in range(25)]).kind == Kind.MEMORY_LEAK


@pytest.mark.parametrize("values", [
    [40 + 40 * (i % 5) / 5 for i in range(40)],      # up and down
    [20 + min(i, 8) * 6 for i in range(40)],         # warms up, then stays level
    [20 + i * 0.3 for i in range(40)],               # climbs, but far from the limit
])
def test_normal_memory_use_is_not_a_leak(values):
    assert feed_memory(values) is None


def test_without_a_limit_only_a_large_rise_counts():
    assert feed_memory([20 + 3 * i for i in range(25)], limit=0) is None
    assert feed_memory([100 + 20 * i for i in range(25)], limit=0).kind == Kind.MEMORY_LEAK


def test_unhealthy_and_new_deployment_forgets_the_past():
    history = AppHistory()
    assert history.observe(T0, snap(health="unhealthy"), [], []).kind == Kind.UNHEALTHY
    history.observe(T0 + 3, snap(), [Exit(at=T0 + i) for i in range(3)], [])
    assert history.observe(T0 + 6, snap(instance="c2"), [], []) is None


# ─── Choosing an action ───

GOOD = Release(image_id="img-good", image="shop:1", created_at=T0 - 9999)


@pytest.mark.parametrize("kind,with_error,age,good,action,code_fix", [
    (Kind.CRASH_LOOP, True, 10, GOOD, Action.ROLL_BACK, True),
    (Kind.CRASH_LOOP, True, 10, None, Action.REPORT, True),
    (Kind.CRASH_LOOP, True, 3600, GOOD, Action.REPORT, True),
    (Kind.REPEATED_ERROR, True, 60, GOOD, Action.ROLL_BACK, True),
    (Kind.REPEATED_ERROR, True, 3600, GOOD, Action.REPORT, True),
    (Kind.BAD_CONFIG, True, 3600, GOOD, Action.ROLL_BACK, False),
    (Kind.OUT_OF_MEMORY, False, 10, GOOD, Action.RESTART, False),
    (Kind.MEMORY_LEAK, False, 10, GOOD, Action.RESTART, True),
    (Kind.UNHEALTHY, False, 10, GOOD, Action.RESTART, False),
    (Kind.STOPPED, False, 3600, GOOD, Action.REPORT, False),
])
def test_rules(kind, with_error, age, good, action, code_fix):
    problem = Problem(kind=kind, title="x", since=T0, error=error(T0) if with_error else None)
    decision = decide(problem, Release(image_id="img-bad", created_at=T0 - age), good)
    assert (decision.action, decision.needs_code_fix) == (action, code_fix)
    assert (decision.target is not None) == (action == Action.ROLL_BACK)


def test_out_of_memory_and_already_back():
    problem = Problem(kind=Kind.OUT_OF_MEMORY, title="x", since=T0)
    assert decide(problem, GOOD, None, running=True).action == Action.WAIT


@pytest.mark.parametrize("flag", ["restored", "database_change"])
def test_no_rollback_from_a_restored_release_or_past_a_database_change(flag):
    release = Release(image_id="img-bad", created_at=T0 - 10, **{flag: True})
    for kind in (Kind.CRASH_LOOP, Kind.BAD_CONFIG):
        assert decide(Problem(kind=kind, title="x", since=T0), release, GOOD).action == Action.REPORT


@pytest.mark.parametrize("tried,age,action", [
    (Action.RESTART, 60, Action.ROLL_BACK),
    (Action.RESTART, 3600, Action.REPORT),
    (Action.WAIT, 60, Action.ROLL_BACK),
    (Action.WAIT, 3600, Action.REPORT),
    (Action.ROLL_BACK, 60, Action.REPORT),
])
def test_what_follows_an_action_that_did_not_help(tried, age, action):
    problem = Problem(kind=Kind.UNHEALTHY, title="x", since=T0)
    assert after_failure(tried, problem, Release(image_id="b", created_at=T0 - age), GOOD).action == action


def test_the_action_count_survives_a_restart_of_guard(tmp_path):
    Store(tmp_path).add_action("shop", T0)
    Store(tmp_path).add_action("shop", T0 + 100)
    assert Store(tmp_path).actions_since("shop", T0 + 50) == 1
    assert Store(tmp_path).actions_since("other", 0) == 0


# ─── The whole loop ───


def test_a_container_that_vanishes_during_the_look_hides_no_other_app():
    """Docker's library lists the containers and then asks about each one. If one was gone by then, Guard saw no app at all."""
    import docker

    class Api:
        def containers(self, **_):
            return [{"Id": "gone"}, {"Id": "shop"}]

        def inspect_container(self, name):
            if name == "gone":
                raise docker.errors.NotFound("No such container")
            return {"Id": name, "Name": f"/{name}"}

    client = docker.DockerClient.__new__(docker.DockerClient)
    client.api = Api()
    assert DockerConnector(client).labelled_apps() == ["shop"]


class FakePlatform:
    name = "docker"

    def __init__(self):
        self.time = T0
        self.state = snap(image="img-good", created=T0 - 60)
        self.crashes, self.log = [], []

    def connect(self): pass
    def now(self): return self.time
    def labelled_apps(self): return ["shop"]
    def snapshot(self, app): return self.state
    def exits(self, instance, since, until): return [e for e in self.crashes if since < e.at <= until]
    def logs(self, instance, since): return [l for l in self.log if l[0] >= since]


@pytest.fixture
def watched(tmp_path):
    platform, said = FakePlatform(), []
    return platform, Guard(platform, Store(tmp_path), [], say=said.append), said, tmp_path / ".pulse" / "incidents"


def run(platform, guard, seconds):
    for _ in range(seconds // 3):
        platform.time += 3
        guard.check_all()


def saved(folder):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


def test_from_good_release_to_crash_to_recovery(watched):
    platform, guard, said, folder = watched
    run(platform, guard, 150)
    assert saved(folder) == [] and any("as good" in s for s in said)

    now = platform.time
    platform.state = snap(instance="c2", image="img-bad", created=now, running=False)
    platform.crashes = [Exit(at=now + i, code=1) for i in (1, 2, 3)]
    platform.log = lines(NODE_CRASH + "\npassword=hunter2hunter2 for ali@example.com", at=now + 3)
    run(platform, guard, 30)
    [incident] = saved(folder)  # one incident, however often it is seen
    assert incident["kind"] == "crash_loop" and incident["watch_only"]
    assert incident["decision"]["action"] == "roll_back"
    assert incident["decision"]["target"]["image_id"] == "img-good"
    assert "hunter2" not in json.dumps(incident) and "ali@" not in json.dumps(incident)
    assert incident["detected_at"] - incident["started_at"] <= 30

    platform.state = snap(instance="c3", image="img-good", created=platform.time)
    platform.crashes, platform.log = [], []  # a new container has its own events and log
    run(platform, guard, 150)
    [incident] = saved(folder)
    assert incident["status"] == "recovered"


def test_crashing_release_is_never_recorded_as_good(watched):
    platform, guard, said, folder = watched
    platform.state = snap(health="unhealthy")
    run(platform, guard, 300)
    assert not any("as good" in s for s in said) and len(saved(folder)) == 1


def test_a_release_that_breaks_later_loses_its_good_mark(watched):
    platform, guard, said, _ = watched
    run(platform, guard, 150)
    bad = snap(instance="c2", image="img-late", created=platform.time)
    platform.state = bad
    run(platform, guard, 150)
    assert guard.store.last_good("shop", GOOD).image_id == "img-late"  # it looked fine for two minutes
    platform.state = bad.model_copy(update={"health": "unhealthy"})
    run(platform, guard, 6)
    assert guard.store.last_good("shop", Release(image_id="next")).image_id == "img-good"
    platform.state = bad
    run(platform, guard, 300)  # quiet again, but it stays off the list
    assert guard.store.last_good("shop", Release(image_id="next")).image_id == "img-good"


def test_an_app_that_is_not_there(watched):
    platform, guard, said, folder = watched
    platform.state = None
    run(platform, guard, 30)
    assert len(said) == 1 and saved(folder) == []


def test_reconnects_with_growing_pauses(watched):
    platform, guard, _, _ = watched
    waits = []

    def fail():
        raise PlatformUnavailable("down")

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 8:
            raise KeyboardInterrupt

    platform.connect = fail
    with pytest.raises(KeyboardInterrupt):
        guard.run(3, sleep=sleep)
    assert waits == [1, 2, 4, 8, 16, 32, 60, 60]


def test_watching_never_loads_the_code_that_acts():
    code = "import sys, app.sentinel.__main__; sys.exit('app.sentinel.docker_actions' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_guard_cannot_change_the_app():
    names = {n for n in dir(DockerConnector) if not n.startswith("_")}
    assert names == {"name", "connect", "now", "labelled_apps", "snapshot", "exits", "logs"}


def test_log_scrubbing_keeps_ordinary_text():
    assert scrub_log("Unexpected token < in JSON at position 0") == "Unexpected token < in JSON at position 0"
    assert "abc12345" not in scrub_log("login with token=abc12345")


# ─── Acting ───


class Inline(Executor):
    """Carries out an action at once, so the tests don't depend on timing."""

    def submit(self, call, *args):
        future = Future()
        try:
            future.set_result(call(*args))
        except Exception as e:
            future.set_exception(e)
        return future


class FakeActions:
    """Changes the fake platform the way Docker would."""

    def __init__(self, platform, restart_helps=False, rollback_helps=True, fails=False):
        self.platform, self.done = platform, []
        self.restart_helps, self.rollback_helps, self.fails = restart_helps, rollback_helps, fails

    def _settle(self, helps):
        if helps:
            self.platform.state = self.platform.state.model_copy(update={"health": "healthy", "running": True})

    def restart(self, instance):
        self.done.append("restart")
        self._settle(self.restart_helps)
        return "Restarted the app"

    def roll_back(self, instance, target):
        self.done.append("roll_back")
        if self.fails:
            raise ActionFailed("The app was put back as it was: broken")
        release = target.model_copy(update={"created_at": self.platform.time, "restored": True})
        self.platform.state = self.platform.state.model_copy(update={"instance": f"r{len(self.done)}", "release": release})
        self.platform.crashes = []  # a new container has its own events
        self._settle(self.rollback_helps)
        return "Rolled back"


@pytest.fixture
def acting(tmp_path):
    """An app whose good release has just been replaced by one that stops answering."""
    def start(database_change=False, **kw):
        platform = FakePlatform()
        guard = Guard(platform, Store(tmp_path), [], say=lambda _: None, actions=FakeActions(platform, **kw), executor=Inline())
        run(platform, guard, 150)
        platform.state = snap(instance="c2", image="img-bad", created=platform.time, health="unhealthy")
        platform.state.release.database_change = database_change
        return platform, guard, guard.actions.done
    return start, tmp_path / ".pulse" / "incidents"


def test_restart_that_helps(acting):
    start, folder = acting
    platform, guard, done = start(restart_helps=True)
    run(platform, guard, 60)
    assert done == ["restart"] and saved(folder)[0]["status"] == "healing"
    run(platform, guard, 90)
    [incident] = saved(folder)
    assert incident["status"] == "recovered" and incident["actions"][0]["worked"] and not incident["watch_only"]


def test_restart_that_does_not_help_is_followed_by_a_rollback(acting):
    start, folder = acting
    platform, guard, done = start()
    run(platform, guard, 150)
    [incident] = saved(folder)  # the rollback belongs to the same incident
    assert done == ["restart", "roll_back"] and incident["status"] == "recovered"
    assert incident["rolled_back_to"]["image_id"] == "img-good"


def test_when_nothing_helps_guard_stops_and_asks(acting):
    start, folder = acting
    platform, guard, done = start(rollback_helps=False)
    run(platform, guard, 900)
    assert done == ["restart", "roll_back"]
    [incident] = saved(folder)
    assert incident["status"] == "needs_person"


def test_a_failed_action_is_not_repeated(acting):
    start, folder = acting
    platform, guard, done = start(fails=True)
    run(platform, guard, 300)
    assert done == ["restart", "roll_back"]
    [incident] = saved(folder)
    assert incident["status"] == "needs_person" and not incident["actions"][1]["worked"]


def test_no_rollback_after_a_database_change(acting):
    start, folder = acting
    platform, guard, done = start(database_change=True)
    run(platform, guard, 300)
    assert done == ["restart"] and "database" in saved(folder)[0]["decision"]["reason"]


def test_at_most_three_actions_in_half_an_hour(acting):
    start, folder = acting
    platform, guard, done = start(restart_helps=True)
    for n in range(5):  # one bad release after the other; each recovers
        platform.state = snap(instance=f"b{n}", image=f"img-bad{n}", created=platform.time, health="unhealthy")
        run(platform, guard, 150)
    assert done == ["restart"] * 3
    assert any(i["status"] == "needs_person" for i in saved(folder))


def test_no_action_when_the_limit_cannot_be_checked(acting):
    start, folder = acting
    platform, guard, done = start()
    path = guard.store._actions
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("damaged", encoding="utf-8")
    run(platform, guard, 30)
    assert done == [] and saved(folder)[0]["status"] == "needs_person"


def test_a_new_deployment_during_an_incident_starts_afresh(acting):
    start, folder = acting
    platform, guard, done = start(rollback_helps=False)
    run(platform, guard, 60)
    platform.state = snap(instance="c9", image="img-fixed", created=platform.time)
    run(platform, guard, 150)
    assert [i["status"] for i in saved(folder)] == ["recovered"]
    assert guard.store.last_good("shop", Release(image_id="next")).image_id == "img-fixed"


def test_out_of_memory_again_after_docker_restarted_it(acting):
    start, folder = acting
    platform, guard, done = start()
    platform.state.health = "healthy"
    platform.crashes = [Exit(at=platform.time + 1, code=137, out_of_memory=True)]
    run(platform, guard, 30)
    assert done == [] and saved(folder)[0]["status"] == "healing"  # it is back: only watch
    platform.crashes = [Exit(at=platform.time + 1, code=137, out_of_memory=True)]
    run(platform, guard, 30)
    assert done == ["roll_back"]


@pytest.mark.parametrize("age, pause, expected", [
    (0, 240, ["roll_back"]),        # soon after the release: go back to the good one
    (20 * 60, 240, []),             # an older release: a person has to look
    (0, 45 * 60, []),               # long ago: a restart is worth another try
])
def test_a_restart_that_only_helps_for_a_while(acting, age, pause, expected):
    """A slow leak is quiet for two minutes after every restart. It looked recovered each time and was never rolled back."""
    start, folder = acting
    platform, guard, done = start()
    platform.state.health = "healthy"
    run(platform, guard, age)
    for wait in (pause, 60):
        platform.crashes = [Exit(at=platform.time + 1, code=137, out_of_memory=True)]
        run(platform, guard, wait)
    assert done == expected
    first, second = sorted(saved(folder), key=lambda i: i["detected_at"])
    assert first["status"] == "recovered"
    assert second["status"] == ("needs_person" if age else "healing")


def test_a_release_that_is_deployed_again_gets_the_same_chances(acting):
    """Guard had restarted it. Then a person went back, and later deployed it again: that is a new start."""
    start, _ = acting
    platform, guard, done = start(restart_helps=True)
    broken = platform.state
    run(platform, guard, 30)
    platform.state = snap(instance="c3", image="img-good", created=platform.time)
    run(platform, guard, 180)
    release = broken.release.model_copy(update={"created_at": platform.time})
    platform.state = broken.model_copy(update={"instance": "c4", "release": release, "health": "unhealthy"})
    run(platform, guard, 30)
    assert done == ["restart", "restart"]


def test_a_person_goes_back_and_forth_while_guard_is_healing(acting):
    start, folder = acting
    platform, guard, done = start()
    broken = platform.state
    run(platform, guard, 6)
    assert done == ["restart"]
    platform.state = snap(instance="c3", image="img-good", created=platform.time)
    run(platform, guard, 30)
    release = broken.release.model_copy(update={"created_at": platform.time})
    platform.state = broken.model_copy(update={"instance": "c4", "release": release})
    run(platform, guard, 60)
    assert done == ["restart", "restart", "roll_back"] and len(saved(folder)) == 2


def test_the_broken_release_is_deployed_again_right_after_the_rollback(acting):
    """Guard said that the rollback did not help, although somebody had brought the broken release back."""
    start, folder = acting
    platform, guard, done = start()
    broken = platform.state
    run(platform, guard, 60)
    assert done == ["restart", "roll_back"]
    release = broken.release.model_copy(update={"created_at": platform.time})
    platform.state = broken.model_copy(update={"instance": "c3", "release": release})
    run(platform, guard, 30)
    assert done == ["restart", "roll_back", "restart"]
    first, second = sorted(saved(folder), key=lambda i: i["detected_at"])
    assert first["status"] == "recovered" and [a["action"] for a in second["actions"]] == ["restart"]
    assert "3 times" in second["timeline"][-1]["text"]  # and not one step more


def test_an_app_that_freezes_again_and_again(acting):
    start, _ = acting
    platform, guard, done = start(restart_helps=True)
    run(platform, guard, 180)
    platform.state = platform.state.model_copy(update={"health": "unhealthy"})
    run(platform, guard, 30)
    assert done == ["restart", "roll_back"]


def test_guard_goes_on_after_it_was_stopped(acting):
    """Its last incident said "Healing" for ever, and a new one began from the start."""
    start, folder = acting
    platform, guard, done = start()
    run(platform, guard, 6)
    assert done == ["restart"]
    second = Guard(platform, guard.store, [], say=lambda _: None, actions=guard.actions, executor=Inline())
    run(platform, second, 30)
    assert done == ["restart", "roll_back"]
    third = Guard(platform, guard.store, [], say=lambda _: None, actions=guard.actions, executor=Inline())
    run(platform, third, 150)
    [incident] = saved(folder)
    assert incident["status"] == "recovered" and done == ["restart", "roll_back"]


def test_only_watching_leaves_an_unfinished_incident_alone(acting):
    start, folder = acting
    platform, guard, done = start()
    run(platform, guard, 6)
    said = []
    run(platform, Guard(platform, guard.store, [], say=said.append), 60)
    assert done == ["restart"] and len(said) < 10
    assert sorted(i["status"] for i in saved(folder)) == ["healing", "open"]


def test_stopping_early_says_that_it_is_not_confirmed(acting):
    start, _ = acting
    platform, guard, _ = start()
    run(platform, guard, 30)
    said = []
    guard._say = said.append
    guard.finish()
    assert len(said) == 1 and "not confirmed yet" in said[0]


def test_other_apps_are_watched_while_one_is_being_healed(tmp_path):
    class Slow(Executor):
        def submit(self, call, *args):
            return Future()  # never ready

    platform = FakePlatform()
    platform.labelled_apps = lambda: ["slow", "shop"]
    guard = Guard(platform, Store(tmp_path), [], say=lambda _: None, actions=FakeActions(platform), executor=Slow())
    platform.state = snap(health="unhealthy")
    run(platform, guard, 6)
    assert {i["app"] for i in saved(tmp_path / ".pulse" / "incidents")} == {"slow", "shop"}
    assert all(app.action for app in guard.apps.values())


def test_guard_finishes_an_action_before_it_stops(acting):
    start, folder = acting
    platform, guard, done = start(restart_helps=True)
    platform.time += 3
    guard.check_all()
    assert guard.apps["shop"].action
    guard.finish()
    assert saved(folder)[0]["actions"][0]["worked"]


def test_guard_says_what_it_already_knows_about_a_release(tmp_path):
    def start():
        platform, said = FakePlatform(), []
        guard = Guard(platform, Store(tmp_path), [], say=said.append)
        guard.check_all()
        return platform, guard, said

    platform, guard, said = start()
    assert "new to Guard" in said[0]
    run(platform, guard, 150)
    assert "already recorded as good" in start()[2][0]  # after a restart of Guard
    guard.store.blame("shop", platform.state.release)
    assert "broke before" in start()[2][0]


# ─── Guard's own trouble ───


def test_one_odd_app_leaves_the_others_watched(tmp_path):
    """An answer nobody expected about one app ended Guard for all of them."""
    class TwoApps(FakePlatform):
        def labelled_apps(self): return ["odd", "shop"]
        def snapshot(self, app):
            if app == "odd":
                raise KeyError("State")
            return self.state

    platform, said = TwoApps(), []
    guard = Guard(platform, Store(tmp_path), [], say=said.append)
    platform.state = snap(health="unhealthy")
    run(platform, guard, 30)
    assert [i["app"] for i in saved(tmp_path / ".pulse" / "incidents")] == ["shop"]
    assert len([s for s in said if "could not be checked" in s]) == 1  # said once, not every three seconds


def test_an_unreachable_platform_is_still_noticed(tmp_path):
    class Gone(FakePlatform):
        def snapshot(self, app): raise PlatformUnavailable("no answer")

    with pytest.raises(PlatformUnavailable):
        Guard(Gone(), Store(tmp_path), [], say=lambda _: None).check_all()


def test_a_full_disk_does_not_stop_the_protection(acting, monkeypatch):
    start, _ = acting
    platform, guard, done = start(restart_helps=True)

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(guard.store, "save", full)
    monkeypatch.setattr(guard.store, "blame", full)
    run(platform, guard, 60)
    assert done == ["restart"] and guard.apps["shop"].incident.status == "healing"


def test_an_action_that_breaks_unexpectedly_asks_for_a_person(acting, monkeypatch):
    start, folder = acting
    platform, guard, _ = start()

    def broken(*_):
        raise ValueError("Docker's answer was not JSON")

    monkeypatch.setattr(guard.actions, "restart", broken)
    run(platform, guard, 30)
    [incident] = saved(folder)
    assert incident["status"] == "needs_person" and not incident["actions"][0]["worked"]
    assert "not JSON" in incident["actions"][0]["detail"]


def test_an_app_that_lost_its_name_in_an_action_is_not_forgotten(acting, monkeypatch):
    """A rollback that could not be undone leaves no container with the app's name."""
    start, folder = acting
    platform, guard, _ = start()

    def lost(*_):
        monkeypatch.setattr(platform, "labelled_apps", lambda: [])
        raise ActionFailed("The app may be down, and could not be put back (x)")

    monkeypatch.setattr(guard.actions, "restart", lost)
    run(platform, guard, 30)
    [incident] = saved(folder)
    assert incident["status"] == "needs_person" and "may be down" in incident["timeline"][-1]["text"]
