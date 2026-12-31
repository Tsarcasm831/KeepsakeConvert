"""The cages must hold, and must leave nothing behind."""
import http.server
import os
import shutil
import stat
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from keepsakeconvert import convert, engines, sandbox

PROBE = """
import os, socket, sys
def attempt(name, action):
    try:
        action(); print(name, "open")
    except Exception:
        print(name, "blocked")
secret, port, own = sys.argv[1:]
attempt("read", lambda: open(secret).read())
attempt("write", lambda: open(secret, "a"))
attempt("list", lambda: os.listdir(os.path.dirname(secret)))
attempt("own", lambda: open(own + "/x.txt", "w"))
attempt("network", lambda: socket.create_connection(("127.0.0.1", int(port)), 3))
"""


@pytest.mark.parametrize("container", [True, False])
def test_a_caged_program_reaches_only_its_own_folder(tmp_path, container):
    secret = tmp_path / "private/secret.txt"
    secret.parent.mkdir()
    secret.write_text("private")
    room = tmp_path / "room"
    room.mkdir()
    sandbox.share(room, container)
    (room / "home").mkdir()
    base = Path(sys.base_prefix)
    if container:
        sandbox.let_read(base)
    else:
        shutil.copytree(base, room / "py", copy_function=shutil.copyfile,
                        ignore=shutil.ignore_patterns("site-packages", "test", "include", "libs", "idlelib", "tcl", "__pycache__"))
        base = room / "py"
    server = http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    code, printed = sandbox.run([str(base / "python.exe"), "-I", "-B", "-c", PROBE, str(secret), str(server.server_port), str(room)],
                                room, room / "home", 40, container)
    server.shutdown()
    seen = dict(line.split() for line in printed.splitlines() if line.strip())
    assert code == 0, printed
    assert (seen["read"], seen["write"], seen["list"], seen["own"]) == ("blocked", "blocked", "blocked", "open")
    if container:  # the other cage cannot promise this: see sandbox.py
        assert seen["network"] == "blocked"
    assert secret.read_text() == "private"


def test_a_caged_program_that_hangs_is_stopped(tmp_path):
    sandbox.share(tmp_path)
    (tmp_path / "home").mkdir()
    sandbox.let_read(Path(sys.base_prefix))
    code, _ = sandbox.run([str(Path(sys.base_prefix) / "python.exe"), "-I", "-c", "import time; time.sleep(60)"],
                          tmp_path, tmp_path / "home", 2)
    assert code is None


def test_the_users_environment_is_not_passed_on(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_API_TOKEN", "secret")
    assert "secret" not in sandbox.environment(tmp_path).values()


def test_read_only_files_are_deleted_too(tmp_path):
    folder = tmp_path / "job"
    folder.mkdir()
    (folder / "lock").write_text("x")
    os.chmod(folder / "lock", stat.S_IREAD)
    sandbox.remove(folder)
    assert not folder.exists()


def test_long_folders_and_other_alphabets_work_and_leave_nothing(tmp_path):
    folder = tmp_path / ("long-" * 14)
    source = tmp_path / "Письмо — тест.txt"
    source.write_text("Привет, мир", encoding="utf-8")
    result = convert.convert(source, "txt", "pdf", folder, convert.Options())
    assert result.name == "Письмо — тест.pdf"
    assert not list(Path(tempfile.gettempdir()).glob(engines.ROOM + "*"))
    sandbox.remove(folder)
    assert not folder.exists()
