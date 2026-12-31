"""Start KeepsakeConvert and open its window."""
from __future__ import annotations

import argparse
import logging
import os
import socket
import subprocess
import tempfile
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from waitress import create_server

from . import sandbox
from .server import create_app

IDLE_HOURS = 12      # a safety net, in case the window vanished without a word
GOODBYE_SECONDS = 75  # long enough for a reload, or for a second window to check in


def sweep() -> None:
    """Delete working copies that a crash or power cut left behind."""
    for folder in Path(tempfile.gettempdir()).glob("keepsakeconvert-*"):
        lock = folder / "running"
        try:
            lock.unlink(missing_ok=True)  # fails while another window is using it
        except OSError:
            continue
        sandbox.remove(folder)


def keep_log() -> None:
    """A short record of refusals, conversions and deletions, to look back on. It names no files."""
    folder = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "KeepsakeConvert"
    activity = logging.getLogger("keepsakeconvert.activity")
    activity.setLevel(logging.INFO)
    activity.propagate = False
    try:
        folder.mkdir(exist_ok=True)
        handler = RotatingFileHandler(folder / "activity.log", maxBytes=200_000, backupCount=1, encoding="utf-8")
    except OSError:
        return  # the program is useful without it
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    activity.addHandler(handler)
    activity.info("started")


def open_window(url: str) -> None:
    """Prefer an app-style window without browser clutter."""
    for base in ("ProgramFiles(x86)", "ProgramFiles"):
        edge = Path(os.environ.get(base, "")) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            subprocess.Popen([str(edge), f"--app={url}", "--window-size=1040,820"])
            return
    webbrowser.open(url)


def watch(app, stop) -> None:
    """Stop, and delete the working copies, once the window has been closed."""
    state = app.extensions["keepsakeconvert"]
    while True:
        time.sleep(5)
        quiet = time.monotonic() - state["seen"]
        busy = any(j.state in ("waiting", "working") for j in list(state["jobs"].values()))
        if quiet > GOODBYE_SECONDS if state["goodbye"] else quiet > IDLE_HOURS * 3600 and not busy:
            stop()  # with the window gone, nobody could save what is still being made


def main() -> None:
    parser = argparse.ArgumentParser(prog="keepsakeconvert", description="Convert documents privately on this computer.")
    parser.add_argument("--port", type=int, default=0, help="port to use (default: any free one)")
    parser.add_argument("--no-window", action="store_true", help="do not open a window")
    options = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    keep_log()
    logging.getLogger("waitress.queue").setLevel(logging.ERROR)
    sweep()
    port = options.port
    if not port:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
    root = Path(tempfile.mkdtemp(prefix="keepsakeconvert-"))
    running = (root / "running").open("w")  # held open so that sweep() leaves this folder alone
    app = create_app(root)
    # 127.0.0.1 only: nothing else on the network can connect.
    server = create_server(app, host="127.0.0.1", port=port, threads=8, max_request_body_size=5 * 1024 ** 3,
                           channel_timeout=600, ident=None)
    url = f"http://127.0.0.1:{port}/#{app.extensions['keepsakeconvert']['key']}"
    print(f"KeepsakeConvert is running at {url}\nClose this window to stop it.", flush=True)

    def stop() -> None:
        jobs = list(app.extensions["keepsakeconvert"]["jobs"].values())
        for job in jobs:
            job.stop.set()
        for _ in range(50):  # let the converters let go of their files
            if not any(j.state == "working" for j in jobs):
                break
            time.sleep(0.1)
        running.close()
        sandbox.remove(root)
        os._exit(0)

    threading.Thread(target=watch, args=(app, stop), daemon=True).start()
    if not options.no_window:
        open_window(url)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    stop()


if __name__ == "__main__":
    main()
