"""Locate and run the local conversion engines, each in its cage (see sandbox.py)."""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from . import sandbox

_HERE = Path(__file__).resolve().parent

_PF = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
_LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))

_CANDIDATES = {
    "libreoffice": ("soffice", [_PF / "LibreOffice/program/soffice.com"]),
    "calibre": ("ebook-convert", [_PF / "Calibre2/ebook-convert.exe"]),
    "pandoc": ("pandoc", [_LOCAL / "Pandoc/pandoc.exe", _PF / "Pandoc/pandoc.exe"]),
    "tesseract": ("tesseract", [_PF / "Tesseract-OCR/tesseract.exe"]),
    "ffmpeg": ("ffmpeg", [_HERE.parent / "engines/ffmpeg/ffmpeg.exe"]),
    "ffprobe": ("ffprobe", [_HERE.parent / "engines/ffmpeg/ffprobe.exe"]),
}


class ConversionError(Exception):
    """A failure whose message is safe and useful to show to the user."""


def find(name: str) -> str | None:
    command, paths = _CANDIDATES[name]
    for path in paths:
        if path.is_file():
            return str(path)
    # Never pick up a program that merely sits in the current folder.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    return shutil.which(command)


def available() -> dict[str, bool]:
    return {name: find(name) is not None for name in _CANDIDATES if name != "ffprobe"}


def run(name: str, args: list[str], cwd: Path, timeout: int = 900) -> subprocess.CompletedProcess:
    """Run an engine in its cage. cwd must have been shared with sandbox.share()."""
    exe = find(name)
    if not exe:
        raise ConversionError(f"The {name} engine is not installed. Run setup.ps1 to install it.")
    if os.environ.get("KEEPSAKECONVERT_INSIDE"):  # the caller is caged, and so are its children
        try:
            done = subprocess.run([exe, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise ConversionError("This file took too long to convert, so it was stopped.") from None
        return done
    command = [exe, *args]
    for program in (Path(exe).parent, _HERE):  # ours holds the filters that Pandoc and Calibre are given
        sandbox.let_read(program)
    if name == "calibre":
        command = [str(Path(exe).with_name("calibre-debug.exe")), "-e", str(_HERE / "calibre_shim.py"), "--", *args]
    home = cwd / f"box-{secrets.token_hex(3)}"
    home.mkdir()
    try:
        code, printed = sandbox.run(command, cwd, home, timeout, container=name != "libreoffice")
    finally:
        sandbox.remove(home)
    if code is None:
        raise ConversionError("This file took too long to convert, so it was stopped.")
    return subprocess.CompletedProcess(command, code, printed, "")


def tesseract_languages() -> tuple[str, ...]:
    exe = find("tesseract")
    if not exe:
        return ()
    done = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, errors="replace", timeout=30,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    return tuple(x.strip() for x in done.stdout.splitlines()[1:] if x.strip() and x.strip() != "osd")


# LibreOffice settings: no macros, no remote content, no update checks, dead proxy.
_LO_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Setup/L10N"><prop oor:name="ooSetupSystemLocale" oor:op="fuse"><value>@LOCALE@</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetProxyType" oor:op="fuse"><value>2</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPSProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPSProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="CrashReport" oor:op="fuse"><value>false</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="CollectUsageInformation" oor:op="fuse"><value>false</value></prop></item>
""" + "".join(  # macros are neither run nor carried into the converted file
    f'<item oor:path="/org.openoffice.Office.{app}/Filter/Import/VBA"><prop oor:name="{what}" oor:op="fuse"><value>false</value></prop></item>\n'
    for app in ("Writer", "Calc", "Impress") for what in ("Load", "Save")) + "</oor:items>\n"

ROOM = f"keepsakeconvert-lo{os.getpid()}-"
AT_ONCE = min(max((os.cpu_count() or 4) // 3, 2), 6)  # conversions side by side
_lo_slots = threading.BoundedSemaphore(AT_ONCE)


def libreoffice(source: Path, target: str, out_dir: Path, infilter: str | None = None) -> Path:
    """Convert with LibreOffice in a throwaway room that holds this one document."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with _lo_slots:
        # In the temporary folder itself, because LibreOffice crashes when paths get long.
        room = Path(tempfile.mkdtemp(prefix=ROOM))
        made, settings = room / "out", room / "profile/user"
        running = (room / "running").open("w")  # held open so that a second window does not sweep it away
        try:
            sandbox.share(room, container=False)
            made.mkdir()
            settings.mkdir(parents=True)
            (settings / "registrymodifications.xcu").write_text(
                _LO_SETTINGS.replace("@LOCALE@", sandbox.region()), encoding="utf-8")
            # A plain name: the cage hides the user's language, and other alphabets with it.
            document = room / f"document{source.suffix}"
            shutil.copyfile(source, document)
            args = [f"-env:UserInstallation={settings.parent.as_uri()}", "--headless", "--norestore", "--nolockcheck"]
            if infilter:
                args.append(f"--infilter={infilter}")
            args += ["--convert-to", target, "--outdir", str(made), str(document)]
            run("libreoffice", args, cwd=room)
            for file in made.iterdir():  # copies only: no links out of the room, no permissions from inside it
                if (file.is_file() and not file.is_symlink() and file.resolve().is_relative_to(room.resolve())
                        and not file.name.startswith(".~lock")):
                    name = file.name if file.stem != "document" else source.stem + file.suffix
                    shutil.copyfile(file, out_dir / name)
        finally:
            running.close()
            sandbox.remove(room)
    output = out_dir / f"{source.stem}.{target.split(':')[0]}"
    if not output.is_file() or output.stat().st_size == 0:
        raise ConversionError("This file could not be read. It may be damaged or password-protected.")
    return output
