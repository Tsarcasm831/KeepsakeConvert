"""Read the text and formatting stored in a Publisher file's Quill stream.

The layout was worked out from the published notes of the libmspub project and
checked against real files. All offsets come from the file, so all are bounded.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

import olefile

_STREAM = "Quill/QuillSub/CONTENTS"
_ON = {0x05, 0x08, 0x0A, 0x78}
_OFF = 0x02
_SHORT = {0x07, 0x10, 0x12, 0x18, 0x1A}
_LONG = {0x20, 0x22, 0x28, 0x2A, 0x38, 0x58, 0x68, 0x70, 0xB8}

BOLD, ITALIC, SIZE, FONTS, COLOR = 0x02, 0x03, 0x0C, 0x24, 0x44
ALIGN, INDENT, LEFT, RIGHT, BEFORE, AFTER, TABS, STYLE, LINE = 0x04, 0x0C, 0x0D, 0x0E, 0x12, 0x13, 0x32, 0x19, 0x34


@dataclass
class Quill:
    text: str
    chars: list[dict]        # one entry per character of text (runs share a dict)
    paragraphs: list[dict]   # likewise
    stories: list[tuple[int, int]]
    fonts: list[str] = field(default_factory=list)

    def font(self, props: dict) -> str | None:
        """Font family of a run. Runs that name none use the first font."""
        index = font_index(props) or 0
        return self.fonts[index] if index < len(self.fonts) else None

    @property
    def formatted(self) -> bool:
        return len(self.chars) == len(self.text) == len(self.paragraphs)


def _properties(block: bytes) -> dict:
    found: dict = {}
    pos = 4
    while pos + 2 <= len(block):
        key, kind = block[pos], block[pos + 1]
        pos += 2
        if kind in _ON or kind == _OFF:
            found.setdefault(key, int(kind != _OFF))
        elif kind in _SHORT and pos + 2 <= len(block):
            found.setdefault(key, struct.unpack_from("<H", block, pos)[0])
            pos += 2
        elif kind in _LONG and pos + 4 <= len(block):
            found.setdefault(key, struct.unpack_from("<i", block, pos)[0])
            pos += 4
        elif kind & 0x80 and pos + 4 <= len(block):
            size = struct.unpack_from("<I", block, pos)[0]
            if size < 4:
                break
            found.setdefault(key, block[pos + 4:pos + size])
            pos += size
        else:
            break
    return found


def font_index(props: dict) -> int | None:
    """Index of the first (western) font named by a character run."""
    data = props.get(FONTS)
    # Entry 0 looks like: 00 88 | 08 00 00 00 | 00 18 | <index>
    if isinstance(data, bytes) and data[:8] == b"\x00\x88\x08\x00\x00\x00\x00\x18" and len(data) >= 10:
        return struct.unpack_from("<H", data, 8)[0]
    return None


def color_index(props: dict) -> int:
    """Index into the publication's colours. 0 is the default text colour."""
    data = props.get(COLOR)
    if isinstance(data, bytes) and data[:2] == b"\x00\x22" and len(data) >= 6:
        return max(struct.unpack_from("<i", data, 2)[0], 0)
    return 0


def tab_stops(props: dict) -> tuple[int, ...]:
    """Custom tab positions of a paragraph, in EMU."""
    data = props.get(TABS)
    if not isinstance(data, bytes):
        return ()
    found = re.findall(rb"\x88[\x0a\x0e]\x00\x00\x00\x00\x20(....)", data, re.S)
    return tuple(sorted(v for v in (struct.unpack("<i", f)[0] for f in found) if 0 < v < 36_000_000))


def read(pub: Path) -> Quill | None:
    with olefile.OleFileIO(str(pub)) as ole:
        if not ole.exists(_STREAM):
            return None
        data = ole.openstream(_STREAM).read()
    chunks: list[tuple[bytes, int, int]] = []
    offset, seen = 0x18, set()
    while offset + 8 <= len(data) and offset not in seen:
        seen.add(offset)
        _, count, following = struct.unpack_from("<HHI", data, offset)
        for i in range(count):
            at = offset + 8 + i * 24
            if at + 24 > len(data):
                break
            name = data[at + 2:at + 6]
            start, size = struct.unpack_from("<II", data, at + 16)
            if start + size <= len(data):
                chunks.append((name, start, size))
        offset = following

    texts = [c for c in chunks if c[0] == b"TEXT"]
    if not texts:
        return None
    text = b"".join(data[s:s + n] for _, s, n in texts).decode("utf-16-le", "replace")
    result = Quill(text, [], [], [])
    if len(texts) == 1 and len(text) * 2 == texts[0][2]:
        result.chars = _runs(data, chunks, b"FDPC", texts[0][1], len(text))
        result.paragraphs = _runs(data, chunks, b"FDPP", texts[0][1], len(text))
    result.fonts = _fonts(data, chunks)
    _inherit(result, _styles(data, chunks))
    for name, start, size in chunks:
        if name == b"STRS" and size >= 8:
            count = struct.unpack_from("<I", data, start)[0]
            if 12 + count * 4 <= size:
                lengths = struct.unpack_from(f"<{count}I", data, start + 12)
                if sum(lengths) == len(text):
                    begin = 0
                    for length in lengths:
                        result.stories.append((begin, begin + length))
                        begin += length
    return result


def _fonts(data: bytes, chunks) -> list[str]:
    for name, start, size in chunks:
        if name != b"FONT" or size < 24:
            continue
        count = struct.unpack_from("<I", data, start + 4)[0]
        if count > 4096 or 20 + count * 4 > size:
            return []
        names = []
        for offset in struct.unpack_from(f"<{count}I", data, start + 20):
            at = start + 20 + offset
            if at + 2 > start + size:
                return []
            length = struct.unpack_from("<H", data, at)[0] * 2
            names.append(data[at + 2:min(at + 2 + length, start + size)].decode("utf-16-le", "replace"))
        return names
    return []


def _styles(data: bytes, chunks) -> list[tuple[dict, dict]]:
    """Named styles as (character, paragraph) properties, in index order."""
    for name, start, size in chunks:
        if name != b"STSH" or size < 24:
            continue
        count = struct.unpack_from("<I", data, start + 4)[0]
        if not 2 <= count <= 4096 or 20 + count * 4 > size:
            continue
        offsets = struct.unpack_from(f"<{count}I", data, start + 20)
        if offsets[0] != count * 4 or max(offsets) + 20 > size:
            continue  # another kind of table shares this chunk name
        entries = []
        for offset in offsets:
            at = start + 20 + offset + 2
            if at + 4 > start + size:
                break
            length = struct.unpack_from("<I", data, at)[0]
            entries.append(_properties(data[at:min(at + length, start + size)]))
        # Similar tables share the shape, but only this one has text sizes.
        if len(entries) == count and SIZE in entries[0]:
            return list(zip(entries[::2], entries[1::2]))
    return []


def _inherit(quill: Quill, styles: list[tuple[dict, dict]]) -> None:
    """Fill properties a run leaves out from its paragraph's named style."""
    if not styles or not quill.formatted:
        return
    merged: dict[tuple, dict] = {}

    def merge(base: dict, own: dict) -> dict:
        key = (id(base), id(own))
        if key not in merged:
            merged[key] = base | own
            # A run may set only its Asian or Arabic font: keep the style's western one.
            if font_index(own) is None and font_index(base) is not None:
                merged[key][FONTS] = base[FONTS]
        return merged[key]

    keep_alive = quill.chars, quill.paragraphs  # ids above must stay unique
    chars, paragraphs = [], []
    for char, paragraph in zip(*keep_alive):
        index = paragraph.get(STYLE, 0)
        style = styles[index] if index < len(styles) else styles[0]
        chars.append(merge(style[0], char))
        paragraphs.append(merge(style[1], paragraph))
    quill.chars, quill.paragraphs = chars, paragraphs


def _runs(data: bytes, chunks, wanted: bytes, base: int, length: int) -> list[dict]:
    """Expand formatting runs to one shared dict per character."""
    expanded: list[dict] = []
    for name, start, size in chunks:
        if name != wanted or size < 8:
            continue
        count = struct.unpack_from("<H", data, start)[0]
        if 8 + count * 6 > size:
            return []
        ends = struct.unpack_from(f"<{count}I", data, start + 8)
        offsets = struct.unpack_from(f"<{count}H", data, start + 8 + count * 4)
        for end, inner in zip(ends, offsets):
            props: dict = {}
            if inner and inner + 4 <= size:
                block = struct.unpack_from("<I", data, start + inner)[0]
                props = _properties(data[start + inner:start + min(inner + block, size)])
            stop = (end - base) // 2
            if not len(expanded) <= stop <= length:
                return []
            expanded += [props] * (stop - len(expanded))
    return expanded if len(expanded) == length else []
