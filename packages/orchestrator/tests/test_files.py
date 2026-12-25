"""The shared file helpers: odd encodings, broken JSON, and files that are in use."""

import os
import threading

import pytest

from app.sentinel.store import Store
from app.utils.files import load_json, read_text, write_atomic


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_reads_what_windows_tools_write(tmp_path, encoding):
    (tmp_path / "a.txt").write_bytes("dist/\nمثال\n".encode(encoding))
    assert read_text(tmp_path / "a.txt") == "dist/\nمثال\n"


@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"null", b"\xff\xff\xff"])
def test_unusable_json_is_none(tmp_path, content):
    (tmp_path / "a.json").write_bytes(content)
    assert load_json(tmp_path / "a.json") is None
    assert load_json(tmp_path / "missing.json") is None


def test_json_of_the_asked_shape(tmp_path):
    (tmp_path / "a.json").write_bytes(b'\xef\xbb\xbf[1, 2]')
    assert load_json(tmp_path / "a.json", list) == [1, 2]


def test_write_replaces_the_file_and_leaves_nothing_behind(tmp_path):
    path = tmp_path / "new" / "a.json"
    write_atomic(path, "one")
    write_atomic(path, "two\n")
    assert path.read_bytes() == b"two\n"
    assert os.listdir(path.parent) == ["a.json"]


def test_many_writers_at_once(tmp_path):
    path, problems = tmp_path / "a.json", []

    def write(n):
        try:
            for _ in range(20):
                write_atomic(path, str(n) * 500)
        except OSError as e:
            problems.append(e)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not problems
    assert len(set(path.read_text())) == 1 and os.listdir(tmp_path) == ["a.json"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows locks files that are being read")
def test_waits_until_a_reader_is_done(tmp_path):
    path = tmp_path / "a.json"
    write_atomic(path, "old")
    reader = open(path)
    threading.Timer(0.2, reader.close).start()
    write_atomic(path, "new")
    assert path.read_text() == "new"


@pytest.mark.skipif(os.name != "nt", reason="only Windows locks files that are being read")
def test_guard_goes_on_while_the_dashboard_reads_an_incident(tmp_path):
    """The dashboard reads these files every few seconds; Guard stopped when both met."""
    store = Store(tmp_path)
    store.link_issue("one", "https://example.test/1")
    reader = open(tmp_path / ".pulse" / "guard" / "issues.json")
    threading.Timer(0.2, reader.close).start()
    store.link_issue("two", "https://example.test/2")
    assert set(store.issues()) == {"one", "two"}
