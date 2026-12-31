"""Do the Python part of a conversion inside the container.

The main program calls call(), which starts this file again as a caged process.
Reading a stranger's PDF or picture therefore never happens in the main program.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from dataclasses import asdict
from pathlib import Path

INSIDE = "KEEPSAKECONVERT_INSIDE"
_ROOT = Path(__file__).resolve().parent


def _tasks() -> dict:
    from . import convert, pubfix, safety, wordlayout

    def step(source, target, path, folder, options):
        choice = convert.Options(**options)
        made = convert.builtin(source, target)(Path(path), Path(folder), choice)
        return {"path": str(made), "notes": choice.notes}

    return {
        "step": step,
        "pages": lambda path, folder, options: {"path": str(convert._select_pages(Path(path), Path(folder), convert.Options(**options)))},
        "disarm": lambda path, kind, folder: {"path": str(safety.disarm(Path(path), kind, Path(folder)))},
        "repair": lambda odg, pub, target: asdict(pubfix.repair(Path(odg), Path(pub), Path(target))),
        "marks": lambda path: wordlayout.size_paragraph_marks(Path(path)),
    }


def call(task: str, *args, folder: Path, timeout: int = 900):
    """Run one task in the container. folder must have been shared with it."""
    if os.environ.get(INSIDE):
        return _tasks()[task](*args)
    from . import engines, sandbox
    home = folder / f"box-{secrets.token_hex(3)}"
    home.mkdir()
    try:
        (home / "ask.json").write_text(json.dumps([task, *(str(a) if isinstance(a, Path) else a for a in args)]), encoding="utf-8")
        python = Path(sys.executable).with_name("python.exe")
        for program in {Path(sys.base_prefix), Path(sys.prefix), _ROOT}:
            sandbox.let_read(program)
        # Load the package by its own path: the folder around it stays closed to the container.
        boot = ("import sys, importlib.util as u; "
                f"s = u.spec_from_file_location('keepsakeconvert', {str(_ROOT / '__init__.py')!r}, "
                f"submodule_search_locations=[{str(_ROOT)!r}]); "
                "m = u.module_from_spec(s); sys.modules['keepsakeconvert'] = m; s.loader.exec_module(m); "
                "from keepsakeconvert import worker; worker.main()")
        code, printed = sandbox.run([str(python), "-I", "-B", "-W", "ignore", "-c", boot, str(home)], folder, home, timeout,
                                    extra={INSIDE: "1"})
        answer = home / "answer.json"
        if code is None:
            raise engines.ConversionError("This file took too long to convert, so it was stopped.")
        if not answer.is_file():
            raise RuntimeError(f"{task} stopped with code {code}: {printed[-1500:]}")
        reply = json.loads(answer.read_text(encoding="utf-8"))
    finally:
        sandbox.remove(home)
    if "refused" in reply:
        raise engines.ConversionError(str(reply["refused"])[:300])
    if "crashed" in reply:
        raise RuntimeError(reply["crashed"])
    return reply["result"]


def main() -> None:
    import traceback

    from .engines import ConversionError
    # As in calibre_shim: private folders would lock the container out.
    make = os.mkdir
    os.mkdir = lambda path, mode=0o777, **options: make(path, 0o777, **options)
    home = Path(sys.argv[1])
    task, *args = json.loads((home / "ask.json").read_text(encoding="utf-8"))
    try:
        reply = {"result": _tasks()[task](*args)}
    except ConversionError as error:
        reply = {"refused": str(error)}
    except MemoryError:
        reply = {"refused": "This file needs too much memory to convert."}
    except Exception:
        reply = {"crashed": traceback.format_exc()[-3000:]}
    (home / "answer.json").write_text(json.dumps(reply), encoding="utf-8")
