"""Measure text with the same installed fonts LibreOffice will use."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont

FALLBACK = "times new roman"


@lru_cache(maxsize=1)
def _installed() -> dict[str, Path]:
    import winreg

    found: dict[str, Path] = {}
    system = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
        except OSError:
            continue
        with key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                label, file, _ = winreg.EnumValue(key, i)
                for name in label.split(" (")[0].split(" & "):
                    found[name.strip().lower()] = system / str(file)
    return found


class Font:
    def __init__(self, path: Path):
        font = TTFont(path, fontNumber=0, lazy=True)
        units = font["head"].unitsPerEm
        cmap, metrics = font.getBestCmap() or {}, font["hmtx"]
        self._widths = {code: metrics[glyph][0] / units for code, glyph in cmap.items()}
        self._glyphs = cmap
        self._pairs: dict = {}
        if "kern" in font:
            for table in font["kern"].kernTables:
                for pair, value in getattr(table, "kernTable", {}).items():
                    self._pairs[pair] = value / units
        hhea, os2 = font["hhea"], font["OS/2"]
        ascent, descent = hhea.ascent, -hhea.descent
        if ascent + descent == 0:
            ascent, descent = os2.usWinAscent, os2.usWinDescent
        self.height = (ascent + descent) / units
        self.ascent = ascent / units

    def kerning(self, first: str, second: str) -> float:
        if not self._pairs:
            return 0.0
        return self._pairs.get((self._glyphs.get(ord(first)), self._glyphs.get(ord(second))), 0.0)

    def width(self, char: str) -> float:
        return self._widths.get(ord(char), 0.5)


@lru_cache(maxsize=256)
def get(family: str, bold: bool = False, italic: bool = False) -> Font:
    installed = _installed()
    suffix = (" bold" if bold else "") + (" italic" if italic else "")
    for name in (family.lower().strip("'\""), FALLBACK, "arial"):
        for candidate in (name + suffix, name, name + " regular"):
            path = installed.get(candidate)
            if path and path.is_file():
                try:
                    return Font(path)
                except Exception:  # an unreadable font only costs accuracy
                    continue
    raise LookupError("No usable fonts are installed")
