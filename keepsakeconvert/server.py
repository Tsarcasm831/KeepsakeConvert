"""The local web server behind the KeepsakeConvert window. It listens on this computer only."""
from __future__ import annotations

import logging
import re
import secrets
import tempfile
import threading
import time
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from . import __version__, convert, engines, formats, sandbox

WEB = Path(__file__).parent / "web"
MAX_UPLOAD = 4 * 1024 ** 3
MAX_FILES = 500
BUNDLE_SECONDS = 15 * 60
log = logging.getLogger("keepsakeconvert")
note = logging.getLogger("keepsakeconvert.activity").info  # kept on disk: never a file name, path or key


@dataclass
class Job:
    id: str
    name: str
    path: Path
    size: int
    format: str
    folder: Path
    state: str = "ready"  # ready, waiting, working, done, failed
    message: str = ""
    target: str = ""
    result: Path | None = None
    notes: list[str] = field(default_factory=list)
    run: int = 0
    stop: threading.Event = field(default_factory=threading.Event)

    def view(self) -> dict:
        data = {"id": self.id, "name": self.name, "size": self.size, "format": self.format,
                "formatName": formats.FORMATS[self.format].name, "group": formats.FORMATS[self.format].group,
                "state": self.state, "message": self.message, "target": self.target, "notes": self.notes}
        if self.state == "done" and self.result:
            data["result"] = {"name": self.result.name, "size": self.result.stat().st_size}
        return data


def clean_name(name: str) -> str:
    """Keep names readable in any language, but safe as a Windows file name."""
    name = re.split(r"[\\/]", name)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f\x7f]', "_", name).strip(" .")
    stem = Path(name).stem[:80].strip(" .") or "document"
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", stem):
        stem = f"_{stem}"
    return stem + Path(name).suffix[:12]


def create_app(workspace: Path | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD
    root = workspace or Path(tempfile.mkdtemp(prefix="keepsakeconvert-"))
    root.mkdir(parents=True, exist_ok=True)
    jobs: dict[str, Job] = {}
    links: dict[str, tuple[Path, str, float]] = {}
    lock = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=engines.AT_ONCE, thread_name_prefix="convert")
    # Other programs and accounts on this computer can reach the port too, so
    # the window must show a key that is made afresh at every start.
    key = secrets.token_urlsafe(32)
    app.extensions["keepsakeconvert"] = {"key": key, "root": root, "jobs": jobs, "seen": time.monotonic(), "goodbye": False, "pool": pool}

    @app.before_request
    def guard():
        # Only this computer's own page may talk to the server. Checking Host
        # stops DNS rebinding; the custom header stops other sites' forms.
        host = (request.host or "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):
            note("refused: wrong address")
            abort(403)
        if (request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")
                or request.headers.get("Origin") not in (None, request.host_url.rstrip("/"))):
            note("refused: another site")
            abort(403)
        # The page itself holds nothing private. Everything else needs the key, or
        # an unguessable link that was handed to someone who had it.
        if request.path.startswith("/api/"):
            if not secrets.compare_digest(request.headers.get("X-KeepsakeConvert", "").encode(), key.encode()):
                note("refused: no key")
                return jsonify(error="Close this window and start KeepsakeConvert again."), 403
            app.extensions["keepsakeconvert"].update(seen=time.monotonic(), goodbye=request.path == "/api/goodbye")

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(413)
    def too_big(_):
        return jsonify(error="That file is larger than 4 GB."), 413

    def job_or_404(job_id: str) -> Job:
        job = jobs.get(job_id)
        if not job:
            abort(404)
        return job

    @app.get("/")
    def index():
        return send_file(WEB / "index.html")

    @app.get("/<any('app.js','style.css','icon.svg'):name>")
    def asset(name):
        return send_file(WEB / name)

    @app.get("/api/info")
    def info():
        return jsonify(version=__version__, engines=engines.available(), languages=convert.languages(),
                       names={e: f.name for e, f in formats.FORMATS.items()} | {convert.SMALLER: "Same format, smaller file"})

    @app.get("/api/ping")
    def ping():
        return jsonify(ok=True)

    @app.post("/api/goodbye")
    def goodbye():
        return "", 204  # guard() took note

    @app.post("/api/files")
    def upload():
        sent = request.files.get("file")
        if not sent or not sent.filename:
            return jsonify(error="No file was received."), 400
        if len(jobs) >= MAX_FILES:
            return jsonify(error="There are too many files in the list. Clear some first."), 429
        job_id = secrets.token_urlsafe(12)
        folder = root / job_id
        (folder / "in").mkdir(parents=True)
        name = clean_name(sent.filename)
        path = folder / "in" / "upload.bin"
        sent.save(path)
        size = path.stat().st_size
        kind = formats.detect(path, name)
        if not size or not kind or not convert.routes(kind):
            sandbox.remove(folder)
            reason = "This file is empty." if not size else "This type of file isn't supported."
            return jsonify(error=reason), 415
        # The engines go by extension, so give the file the one it deserves.
        path = path.replace(folder / "in" / f"{Path(name).stem}.{kind}")
        job = Job(job_id, name, path, size, kind, folder)
        with lock:
            jobs[job_id] = job
        return jsonify(job.view() | convert.suggestions(kind)), 201

    @app.post("/api/files/<job_id>/convert")
    def start(job_id):
        job = job_or_404(job_id)
        wanted = request.get_json(silent=True) or {}
        target = str(wanted.get("target", ""))
        if (target not in convert.routes(job.format) and not target == job.format == "pdf"
                and not (target == convert.SMALLER and convert.can_shrink(job.format))):
            return jsonify(error="That conversion isn't available."), 400
        try:
            options = convert.Options(
                dpi=min(max(int(wanted.get("dpi", 200)), 50), 600),
                quality=min(max(int(wanted.get("quality", 92)), 10), 100),
                pages=str(wanted.get("pages", ""))[:200], language=str(wanted.get("language", "eng"))[:20],
                strong=wanted.get("strong") is True)
        except (TypeError, ValueError):
            return jsonify(error="Those settings aren't valid."), 400
        with lock:
            if job.state in ("waiting", "working"):
                return jsonify(error="This file is already being converted."), 409
            job.run += 1
            job.state, job.message, job.target, job.result, job.notes = "waiting", "Waiting", target, None, []
        pool.submit(work, job, job.run, target, options)
        return jsonify(job.view()), 202

    def work(job: Job, run: int, target: str, options: convert.Options) -> None:
        if job.id not in jobs:
            return
        job.state, job.message = "working", "Starting"
        sandbox.cancelled.set(job.stop)
        folder = job.folder / f"run{run}"
        for old in job.folder.glob("run*"):
            sandbox.remove(old)

        def progress(text: str) -> None:
            job.message = text

        try:
            result = convert.convert(job.path, job.format, target, folder, options, progress)
            job.result, job.notes, job.message, job.state = result, options.notes, "", "done"
            note("converted %s to %s", job.format, target)
        except convert.ConversionError as error:
            job.message, job.state = str(error), "failed"
            note("could not convert %s to %s", job.format, target)
        except Exception:
            # Details stay in the local console: names and content are private.
            log.error("Conversion %s to %s failed:\n%s", job.format, target, traceback.format_exc())
            job.message, job.state = "Something went wrong while converting this file.", "failed"
            note("error converting %s to %s", job.format, target)
        if job.id not in jobs:
            sandbox.remove(job.folder)

    @app.get("/api/files")
    def everything():
        return jsonify(files=[job.view() for job in list(jobs.values())])

    @app.get("/api/files/<job_id>")
    def status(job_id):
        return jsonify(job_or_404(job_id).view())

    @app.delete("/api/files/<job_id>")
    def remove(job_id):
        with lock:
            job = jobs.pop(job_id, None)
        drop_bundles()  # it may hold the file that was just removed
        if job:
            job.stop.set()
            note("deleted one %s and its copies", job.format)
            if job.state != "working":
                sandbox.remove(job.folder)
        return "", 204

    @app.post("/api/files/<job_id>/link")
    def link(job_id):
        job = job_or_404(job_id)
        if job.state != "done" or not job.result:
            abort(404)
        return jsonify(url=make_link(job.result, job.result.name))

    @app.post("/api/bundle")
    def bundle_all():
        ready = [j for j in list(jobs.values()) if j.state == "done" and j.result]
        if not ready:
            abort(404)
        drop_bundles()
        bundle = root / f"all-{secrets.token_hex(6)}.zip"
        used: set[str] = set()
        with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
            for job in ready:
                name, number = job.result.name, 2
                while name.lower() in used:
                    name = f"{job.result.stem} ({number}){job.result.suffix}"
                    number += 1
                used.add(name.lower())
                archive.write(job.result, name)
        timer = threading.Timer(BUNDLE_SECONDS, drop_bundles, [bundle])
        timer.daemon = True
        timer.start()
        return jsonify(url=make_link(bundle, "Converted files.zip"))

    def make_link(path: Path, name: str) -> str:
        """A link that works once, for a minute: a download cannot carry the key itself."""
        now = time.monotonic()
        for old in [t for t, (_, _, until) in list(links.items()) if until < now]:
            links.pop(old, None)
        ticket = secrets.token_urlsafe(24)
        links[ticket] = (path, name, now + 60)
        return f"/save/{ticket}"

    def drop_bundles(*only: Path) -> None:
        for bundle in only or root.glob("all-*.zip"):
            try:
                bundle.unlink(missing_ok=True)
            except OSError:
                pass  # still being saved; the next clean-up or the end of the program gets it

    @app.get("/save/<ticket>")
    def save(ticket):
        path, name, until = links.pop(ticket, (None, "", 0.0))
        if not path or until < time.monotonic() or not path.is_file():
            note("refused: bad link")
            abort(404)
        return send_file(path, as_attachment=True, download_name=name, mimetype="application/octet-stream")

    return app
