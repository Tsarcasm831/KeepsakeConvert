"""Repair what LibreOffice loses when it imports Microsoft Publisher files.

LibreOffice places Publisher objects correctly but ignores text wrapping, so
pictures cover text. It also drops picture cropping and rotation, and prints a
literal "#" for page numbers. This module restores those in the intermediate ODG
drawing, so every output format benefits.
"""
from __future__ import annotations

import copy
import hashlib
import io
import math
import re
import struct
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

import olefile
from lxml import etree
from PIL import Image

from . import fonts, quill

_NS = {
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "manifest": "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0",
}


def _n(name: str) -> str:
    prefix, local = name.split(":")
    return f"{{{_NS[prefix]}}}{local}"


def _cm(value: str | None, default: float = 0.0) -> float:
    match = re.fullmatch(r"(-?[\d.]+)(cm|mm|in|pt)", value or "")
    if not match:
        return default
    return float(match[1]) * {"cm": 1, "mm": 0.1, "in": 2.54, "pt": 2.54 / 72}[match[2]]


PT = 2.54 / 72
EMU = 360000
MIN_SEGMENT = 2.0  # cm; narrower gaps beside a picture stay empty


# --- Publisher drawing records -------------------------------------------------

@dataclass
class PictureInfo:
    crop: tuple[float, float, float, float]  # top, bottom, left, right fractions


def picture_key(data: bytes) -> str:
    """Identify a picture, ignoring the stray bytes LibreOffice appends to it."""
    if data.startswith(b"\xff\xd8"):
        end = data.rfind(b"\xff\xd9") + 2
    else:
        end = data.rfind(b"IEND") + 8
    return hashlib.sha1(data[:end] if end > 8 else data, usedforsecurity=False).hexdigest()


_CONTAINERS = {0xF000, 0xF001, 0xF002, 0xF003, 0xF004}


def read_pictures(pub: Path) -> dict[str, list[PictureInfo]]:
    """Map the SHA-1 of each embedded picture to the crops applied to it."""
    with olefile.OleFileIO(str(pub)) as ole:
        if not ole.exists("Escher/EscherStm"):
            return {}
        data = ole.openstream("Escher/EscherStm").read()
        delay = ole.openstream("Escher/EscherDelayStm").read() if ole.exists("Escher/EscherDelayStm") else b""
    shapes: list[dict[int, int]] = []
    stores: list[bytes] = []

    def walk(pos: int, end: int, shape: dict[int, int], depth: int = 0) -> None:
        while pos + 8 <= end and depth < 40:
            version, kind, length = struct.unpack_from("<HHI", data, pos)
            if not 0xF000 <= kind <= 0xF200:
                return  # Publisher pads containers with zeroes
            # Publisher anchors carry an extra 4-byte length after the header.
            start = pos + 8 + (4 if kind in (0xF00D, 0xF010, 0xF011) else 0)
            stop = start + length
            if stop > len(data):
                return
            if kind in _CONTAINERS:
                child = {} if kind == 0xF004 else shape
                if kind == 0xF004:
                    shapes.append(child)
                walk(start, stop, child, depth + 1)
            elif kind == 0xF007:
                stores.append(data[start:stop])
            elif kind == 0xF00B:
                for i in range(min(version >> 4, length // 6)):
                    prop, value = struct.unpack_from("<Hi", data, start + i * 6)
                    shape[prop & 0x3FFF] = value
            pos = stop + (4 if kind in (0xF000, 0xF002) else 0)

    walk(0, len(data), {})
    result: dict[str, list[PictureInfo]] = defaultdict(list)
    for shape in shapes:
        index = shape.get(260, 0)
        if not 0 < index <= len(stores) or len(stores[index - 1]) < 32:
            continue
        offset = struct.unpack_from("<I", stores[index - 1], 28)[0]
        if offset + 8 > len(delay):
            continue
        blob = delay[offset + 8:offset + 8 + struct.unpack_from("<I", delay, offset + 4)[0]]
        magic = min((p for p in (blob.find(b"\xff\xd8\xff", 0, 64), blob.find(b"\x89PNG", 0, 64)) if p >= 0), default=-1)
        if magic < 0:
            continue
        crop = tuple(shape.get(p, 0) / 65536 for p in (256, 257, 258, 259))
        if all(-0.001 <= c < 0.95 for c in crop) and crop[0] + crop[1] < 0.95 and crop[2] + crop[3] < 0.95:
            result[picture_key(blob[magic:])].append(PictureInfo(crop))
    return dict(result)


# --- text layout ---------------------------------------------------------------

@dataclass
class Rect:
    left: float
    top: float
    right: float
    bottom: float

    def overlaps(self, other: "Rect") -> bool:
        return (self.left < other.right and other.left < self.right
                and self.top < other.bottom and other.top < self.bottom)


@dataclass
class Atom:
    """One character, tab or break, with the span it came from."""
    kind: str
    char: str
    style: str | None
    width: float
    height: float
    ascent: float


@dataclass
class Piece:
    """Consecutive lines that share the same free horizontal space."""
    left: float
    right: float
    skip: float
    atoms: list[Atom] = field(default_factory=list)
    lines: int = 0


@dataclass
class Report:
    page_numbers: int = 0
    pictures_cropped: int = 0
    pictures_rotated: int = 0
    paragraphs_restored: int = 0
    text_boxes_wrapped: int = 0
    linked_stories: int = 0
    tab: float = 0


class _Repair:
    def __init__(self, odg: Path, pub: Path):
        with zipfile.ZipFile(odg) as archive:
            self.files = {i.filename: archive.read(i) for i in archive.infolist()}
        parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
        self.content = etree.fromstring(self.files["content.xml"], parser)
        self.styles_doc = etree.fromstring(self.files["styles.xml"], parser)
        self.manifest = etree.fromstring(self.files["META-INF/manifest.xml"], parser)
        self.auto = self.content.find(".//{urn:oasis:names:tc:opendocument:xmlns:office:1.0}automatic-styles")
        self.styles = {s.get(_n("style:name")): s for doc in (self.styles_doc, self.content)
                       for s in doc.iter(_n("style:style"))}
        self.pictures = read_pictures(pub)
        self.quill = quill.read(pub)
        self.raw = self.quill.text if self.quill else ""
        self.raw_index = [i for i, c in enumerate(self.raw) if c.strip()]
        self.raw_compact = "".join(self.raw[i] for i in self.raw_index)
        self.report = Report()
        self.counter = 0
        self.links: list[list] = []  # text boxes that share one story, in order
        self.tab = 1.25
        for default in self.styles_doc.iter(_n("style:default-style")):
            props = default.find(_n("style:paragraph-properties"))
            if default.get(_n("style:family")) == "graphic" and props is not None:
                self.tab = _cm(props.get(_n("style:tab-stop-distance")), self.tab) or self.tab

    # styles

    def props(self, name: str | None, kind: str) -> dict[str, str]:
        chain, seen = [], set()
        while name in self.styles and name not in seen:
            seen.add(name)
            chain.append(self.styles[name])
            name = self.styles[name].get(_n("style:parent-style-name"))
        merged: dict[str, str] = {}
        for style in reversed(chain):
            node = style.find(_n(f"style:{kind}-properties"))
            if node is not None:
                merged.update(node.attrib)
        return merged

    def derive(self, base: str | None, family: str, kind: str, changes: dict[str, str]) -> str:
        self.counter += 1
        name = f"dc{self.counter}"
        if base in self.styles:
            style = copy.deepcopy(self.styles[base])
        else:
            style = etree.Element(_n("style:style"))
            style.set(_n("style:family"), family)
        style.set(_n("style:name"), name)
        node = style.find(_n(f"style:{kind}-properties"))
        if node is None:
            node = etree.Element(_n(f"style:{kind}-properties"))
            style.insert(1 if kind == "paragraph" and style.find(_n("style:graphic-properties")) is not None else 0, node)
        for key, value in changes.items():
            node.set(_n(key), value)
        self.auto.append(style)
        self.styles[name] = style
        return name

    def declare_font(self, family: str) -> None:
        faces = self.content.find(".//{urn:oasis:names:tc:opendocument:xmlns:office:1.0}font-face-decls")
        if faces is None or any(f.get(_n("style:name")) == family for f in faces):
            return
        face = etree.SubElement(faces, _n("style:font-face"))
        face.set(_n("style:name"), family)
        face.set(_n("svg:font-family"), f"'{family}'")

    def restore_heights(self) -> None:
        """Undo the growth of text boxes that the importer stretched to fit."""
        for frame in self.content.iter(_n("draw:frame")):
            area = self.rect(frame)
            if area is None or frame.find(_n("draw:text-box")) is None:
                continue
            graphic = self.props(frame.get(_n("draw:style-name")), "graphic")
            height = sum(_cm(graphic.get(_n(k))) for k in ("fo:min-height", "fo:padding-top", "fo:padding-bottom"))
            grown = area.bottom - area.top - height
            if _cm(graphic.get(_n("fo:min-height"))) < 0.1 or grown < 0.02:
                continue
            anchor = {"middle": 0.5, "bottom": 1.0}.get(graphic.get(_n("draw:textarea-vertical-align")), 0)
            frame.set(_n("svg:height"), f"{height:.3f}cm")
            frame.set(_n("svg:y"), f"{area.top + grown * anchor:.3f}cm")

    # page numbers

    def fix_page_numbers(self) -> set:
        """Turn "#" placeholders into page numbers.

        A lone "#" counts only when several pages repeat it in the same place;
        "Page #" and the like are unambiguous.
        """
        lone, chosen = defaultdict(list), []
        for doc in (self.content, self.styles_doc):
            for frame in doc.iter(_n("draw:frame")):
                text = "".join(frame.itertext()).strip()
                if text == "#":
                    lone[(frame.get(_n("svg:x")), frame.get(_n("svg:y")))].append(frame)
                elif re.fullmatch(r"(?:page|pg\.?|p\.|стр\.?|страница|seite|página|-|–)\s*#\s*[-–]?", text, re.I):
                    chosen.append(frame)
        for frames in lone.values():
            if len(frames) > 1:
                chosen += frames
        for frame in chosen:
            for node in frame.iter(_n("text:span"), _n("text:p")):
                before, mark, after = (node.text or "").partition("#")
                if mark:
                    node.text = before or None
                    number = etree.Element(_n("text:page-number"))
                    number.text, number.tail = "<number>", after or None
                    node.insert(0, number)
                    self.report.page_numbers += 1
        return set(chosen)

    # pictures

    def fix_pictures(self) -> None:
        fills = {f.get(_n("draw:name")): f for f in self.styles_doc.iter(_n("draw:fill-image"))}
        for shape in list(self.content.iter(_n("draw:polygon"))):
            graphic = self.props(shape.get(_n("draw:style-name")), "graphic")
            fill = fills.get(graphic.get(_n("draw:fill-image-name")))
            points = [tuple(map(float, p.split(","))) for p in (shape.get(_n("draw:points")) or "").split()]
            if graphic.get(_n("draw:fill")) != "bitmap" or fill is None or len(points) != 4:
                continue
            source = self.files.get(fill.get(_n("xlink:href")) or "")
            if not source:
                continue
            infos = self.pictures.get(picture_key(source), [])
            crops = {i.crop for i in infos}
            crop = next(iter(crops)) if len(crops) == 1 else (0, 0, 0, 0)
            if max(crop) < 0.002:
                crop = (0, 0, 0, 0)
            (ax, ay), (bx, by), (cx, cy) = points[:3]
            width, height = math.hypot(bx - ax, by - ay), math.hypot(cx - bx, cy - by)
            angle = math.degrees(math.atan2(by - ay, bx - ax))  # clockwise on screen
            mirrored = (bx - ax) * (cy - by) - (by - ay) * (cx - bx) < 0
            if not width or not height or (not any(crop) and abs(angle) < 0.2 and not mirrored):
                continue
            image = Image.open(io.BytesIO(source))
            keep = image.format if image.format in ("JPEG", "PNG") else "PNG"
            icc = image.info.get("icc_profile")
            if any(crop):
                w, h = image.size
                image = image.crop((round(crop[2] * w), round(crop[0] * h),
                                    round((1 - crop[3]) * w), round((1 - crop[1]) * h)))
                self.report.pictures_cropped += 1
            if mirrored:
                image = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            quarter = round(angle / 90) * 90
            if abs(angle - quarter) < 0.2:
                turns = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                         -180: Image.Transpose.ROTATE_180, -90: Image.Transpose.ROTATE_90}
                if quarter:
                    image = image.transpose(turns[quarter])
            else:
                # Undo the frame's stretch first so the angle is true, then rotate.
                scale = max(image.width / width, image.height / height)
                image = image.convert("RGBA").resize((round(width * scale), round(height * scale)), Image.Resampling.LANCZOS)
                image = image.rotate(-angle, expand=True, resample=Image.Resampling.BICUBIC)
                keep = "PNG"
            if abs(angle) >= 0.2 or mirrored:
                self.report.pictures_rotated += 1
            buffer = io.BytesIO()
            if keep == "JPEG":
                image.save(buffer, "JPEG", quality=95, subsampling=0, icc_profile=icc)
            else:
                image.save(buffer, "PNG", icc_profile=icc)
            self.counter += 1
            path = f"Pictures/keepsakeconvert{self.counter}.{'jpg' if keep == 'JPEG' else 'png'}"
            self.files[path] = buffer.getvalue()
            entry = etree.SubElement(self.manifest, _n("manifest:file-entry"))
            entry.set(_n("manifest:full-path"), path)
            entry.set(_n("manifest:media-type"), "image/jpeg" if keep == "JPEG" else "image/png")
            new_fill = copy.deepcopy(fill)
            new_fill.set(_n("draw:name"), f"KeepsakeConvert{self.counter}")
            new_fill.attrib.pop(_n("draw:display-name"), None)
            new_fill.set(_n("xlink:href"), path)
            fill.getparent().append(new_fill)
            shape.set(_n("draw:style-name"), self.derive(
                shape.get(_n("draw:style-name")), "graphic", "graphic",
                {"draw:fill-image-name": new_fill.get(_n("draw:name"))}))
            # The shape's text style repeats the fill and would win over the above.
            text_style = shape.get(_n("draw:text-style-name"))
            if text_style in self.styles:
                derived = self.derive(text_style, "paragraph", "paragraph", {})
                shape.set(_n("draw:text-style-name"), derived)
                for node in self.styles[derived].iter():
                    if node.get(_n("draw:fill-image-name")):
                        node.set(_n("draw:fill-image-name"), new_fill.get(_n("draw:name")))

    # paragraphs

    def match_boxes(self) -> list[tuple]:
        """Pair each text box with its range in the raw text.

        Non-space characters are compared, since the importer replaces lost
        breaks with an unpredictable amount of space.
        """
        pages = {page: i for i, page in enumerate(self.content.iter(_n("draw:page")))}
        candidates = []
        for box in self.content.iter(_n("draw:text-box")):
            paragraphs = list(box)
            if any(p.tag != _n("text:p") for p in paragraphs):
                continue
            flows = [self.atoms(p) for p in paragraphs]
            if any(f is None for f in flows):
                continue
            solid = [(p, a) for p, f in zip(paragraphs, flows) for a in f if a.char.strip()]
            compact = "".join(a.char for _, a in solid)
            if compact:
                page = next((pages[a] for a in box.iterancestors() if a in pages), -1)
                candidates.append((box, solid, compact, page))

        # Linked boxes all hold the same text, but so do separate stories made
        # from a template. With as many occurrences as boxes, each box has its
        # own. With one, every box shares it. In between, boxes on one page
        # share an occurrence.
        boxes_with = Counter(c for _, _, c, _ in candidates)
        places: dict[str, dict[int, int]] = {}
        cursor = 0
        for number, (box, solid, compact, page) in enumerate(candidates):
            if boxes_with[compact] > 1 and self.raw_compact.count(compact) >= boxes_with[compact]:
                page = len(pages) + number  # a key of its own
                candidates[number] = (box, solid, compact, page)
            if compact in places:
                known = places[compact]
                if page not in known:
                    last = known[max(known)]
                    after = self.raw_compact.find(compact, last + 1) if last >= 0 else -1
                    known[page] = after if after >= 0 else last
                continue
            found = self.raw_compact.find(compact, 0 if len(compact) >= 20 else cursor)
            places[compact] = {page: found}
            if found >= 0:
                cursor = found + len(compact)
        matches = []
        for box, solid, compact, page in candidates:
            found = places[compact][page]
            if found >= 0:
                matches.append((box, solid, self.raw_index[found:found + len(compact)]))
        return matches

    def learn_formats(self, matches) -> dict | None:
        """Check the raw formatting against what was imported, and learn defaults.

        Returns None when the two disagree too often to trust the raw reading.
        """
        q = self.quill
        sizes, agree, total = Counter(), 0, 0
        colors: dict[int, Counter] = defaultdict(Counter)
        for _, solid, positions in matches:
            for (_, atom), at in zip(solid, positions):
                text, raw = self.props(atom.style, "text"), q.chars[at]
                size = _cm(text.get(_n("fo:font-size"))) / PT
                colors[quill.color_index(raw)][text.get(_n("fo:color"), "#000000")] += 1
                if quill.SIZE in raw:
                    total += 1
                    agree += abs(size - raw[quill.SIZE] / 12700) < 0.6
                else:
                    sizes[round(size, 1)] += 1
        if total and agree / total < 0.7:
            return None
        # The importer smears colours onto neighbouring letters, so go by majority.
        palette = {index: seen.most_common(1)[0][0] for index, seen in colors.items()}
        return {"size": sizes.most_common(1)[0][0] if sizes else None, "colors": palette}

    def infer_tab_width(self) -> None:
        """Pick the default tab width that lines up the most typed-in columns.

        The value is not in any record we can read, but people press Tab until
        columns line up, so the right width is the one where they do.
        """
        q, rows, start = self.quill, [], 0
        for line in self.raw.split("\r"):
            stop = start + len(line)
            if re.fullmatch(r"[^\t]*\S *\t+ ?[^\t]+", line) and not quill.tab_stops(q.paragraphs[start]):
                rows.append((start, stop, q.paragraphs[start].get(quill.LEFT, 0) / EMU))
            else:
                rows.append(None)
            start = stop + 1
        best = {}
        for width in (1.0, 1.25, 1.27):
            groups, group = [], []
            for row in [*rows, None]:
                if row is None:
                    if len(group) >= 4:
                        groups.append(group)
                    group = []
                    continue
                x = row[2]
                for at in range(row[0], row[1]):
                    char, raw = self.raw[at], q.chars[at]
                    if char == "\t":
                        x = (int(x / width + 1e-6) + 1) * width
                        if self.raw[at + 1] != "\t":
                            break
                    else:
                        face = fonts.get(fonts.FALLBACK, bool(raw.get(quill.BOLD)), bool(raw.get(quill.ITALIC)))
                        x += face.width(char) * raw.get(quill.SIZE, 127000) / EMU
                group.append(round(x, 2))
            best[width] = (sum(Counter(g).most_common(1)[0][1] for g in groups), sum(map(len, groups)))
        width = max(best, key=lambda w: best[w][0])
        if best[width][1] >= 8 and best[width][0] >= 0.75 * best[width][1]:
            self.tab = width

    def rebuild_text(self) -> None:
        """Rebuild text boxes from the raw story: paragraphs, tabs and formatting."""
        q = self.quill
        if not q or not q.formatted:
            return
        matches = self.match_boxes()
        learned = self.learn_formats(matches)
        if learned is None:
            return
        self.infer_tab_width()
        text_styles: dict[tuple, str] = {}
        paragraph_styles: dict[tuple, str] = {}

        def text_style(base: str | None, raw: dict) -> str:
            size = raw[quill.SIZE] / 12700 if quill.SIZE in raw else learned["size"]
            key = (base, bool(raw.get(quill.BOLD)), bool(raw.get(quill.ITALIC)), size, q.font(raw),
                   learned["colors"].get(quill.color_index(raw)))
            if key not in text_styles:
                changes = {}
                family = key[4]
                if key[5]:
                    changes["fo:color"] = key[5]
                for script in ("", "-asian", "-complex"):
                    ns = "fo" if not script else "style"
                    changes[f"{ns}:font-weight{script}"] = "bold" if key[1] else "normal"
                    changes[f"{ns}:font-style{script}"] = "italic" if key[2] else "normal"
                    if size and 1 <= size <= 1000:
                        changes[f"{ns}:font-size{script}"] = f"{size:g}pt"
                    if family:
                        self.declare_font(family)
                        changes[f"style:font-name{script}"] = family
                text_styles[key] = self.derive(base, "text", "text", changes)
            return text_styles[key]

        # LibreOffice Draw ignores a changed default tab width, so spell it out.
        even = tuple(round(self.tab * i * EMU) for i in range(1, 31))

        def paragraph_style(base: str | None, raw: dict, tabbed: bool) -> str:
            wanted = (quill.ALIGN, quill.INDENT, quill.LEFT, quill.RIGHT, quill.BEFORE, quill.AFTER, quill.LINE)
            stops = quill.tab_stops(raw) or (even if tabbed else ())
            key = (base, stops, *(raw.get(k) for k in wanted))
            if key not in paragraph_styles:
                def length(code: int) -> str:
                    value = raw.get(code, 0) / EMU
                    return f"{value if abs(value) < 100 else 0:.3f}cm"
                changes = {"fo:text-indent": length(quill.INDENT), "fo:margin-left": length(quill.LEFT),
                           "fo:margin-right": length(quill.RIGHT), "fo:margin-top": length(quill.BEFORE),
                           "fo:margin-bottom": length(quill.AFTER)}
                align = {1: "right", 2: "center", 6: "justify"}.get(raw.get(quill.ALIGN, 0) & 0xFF, "left")
                changes["fo:text-align"] = align
                percent = raw.get(quill.LINE, 0) / 12192
                changes["fo:line-height"] = f"{percent:.0f}%" if 50 <= percent <= 400 else "100%"
                name = paragraph_styles[key] = self.derive(base, "paragraph", "paragraph", changes)
                if stops:
                    props = self.styles[name].find(_n("style:paragraph-properties"))
                    for old_stops in props.findall(_n("style:tab-stops")):
                        props.remove(old_stops)
                    holder = etree.SubElement(props, _n("style:tab-stops"))
                    for stop in stops:
                        etree.SubElement(holder, _n("style:tab-stop")).set(_n("style:position"), f"{stop / EMU:.3f}cm")
            return paragraph_styles[key]

        shared = defaultdict(list)
        for box, _, positions in matches:
            if len(positions) >= 20:
                shared[(positions[0], positions[-1])].append(box)
        self.links = [boxes for boxes in shared.values() if len(boxes) > 1]

        for box, solid, positions in matches:
            start, stop = positions[0], positions[-1] + 1
            story = next(((a, b) for a, b in q.stories if a <= start and stop <= b), None)
            old = list(box)
            whole = story is not None and not self.raw[story[0]:start].strip() and not self.raw[stop:story[1]].strip()
            keep_before, keep_after = [], []
            if whole:
                start, stop = story
                if stop > start and self.raw[stop - 1] == "\r":
                    stop -= 1  # the story terminator, not a visible paragraph
            else:
                keep_before = old[:old.index(solid[0][0])]
                keep_after = old[old.index(solid[-1][0]) + 1:]
            origin = dict(zip(positions, solid))
            paragraph, atom = solid[0]
            built, current = [], []
            source = paragraph

            def finish(at: int) -> None:
                node = etree.Element(_n("text:p"))
                raw = q.paragraphs[min(at, len(q.paragraphs) - 1)]
                node.set(_n("text:style-name"), paragraph_style(
                    source.get(_n("text:style-name")), raw, any(a.kind == "tab" for a in current)))
                if not current:
                    current.append(Atom("empty", "", text_style(atom.style, q.chars[min(at, len(q.chars) - 1)]), 0, 0, 0))
                self.write(node, current, trim=False)
                built.append(node)
                current.clear()

            for at in range(start, stop):
                if at in origin:
                    source, atom = origin[at]
                char = self.raw[at]
                if char == "\r":
                    finish(at)
                    self.report.paragraphs_restored += 1
                    continue
                kind = {"\t": "tab", "\x0b": "break", "\n": "break"}.get(char, "char")
                if kind == "char" and ord(char) < 32:
                    continue
                current.append(Atom(kind, char if kind == "char" else "", text_style(atom.style, q.chars[at]), 0, 0, 0))
            finish(stop)
            self.report.paragraphs_restored -= len(old) - len(keep_before) - len(keep_after) - 1
            for node in old:
                box.remove(node)
            box.extend([*keep_before, *built, *keep_after])

    # wrapping

    def rect(self, node) -> Rect | None:
        if node.get(_n("draw:transform")):
            return None
        x, y = node.get(_n("svg:x")), node.get(_n("svg:y"))
        w, h = _cm(node.get(_n("svg:width"))), _cm(node.get(_n("svg:height")))
        if x is None or y is None or not w or not h:
            return None
        return Rect(_cm(x), _cm(y), _cm(x) + w, _cm(y) + h)

    def solid(self, node) -> bool:
        if node.tag == _n("draw:frame"):
            box = node.find(_n("draw:text-box"))
            return box is None or bool("".join(node.itertext()).strip())
        graphic = self.props(node.get(_n("draw:style-name")), "graphic")
        return graphic.get(_n("draw:fill"), "none") != "none" or graphic.get(_n("draw:stroke"), "none") != "none"

    def atoms(self, paragraph) -> list[Atom] | None:
        result: list[Atom] = []

        def add(text: str | None, style: str | None) -> None:
            face, size = self.face(style, paragraph)
            for char in text or "":
                if result and result[-1].kind == "char" and result[-1].style == style:
                    result[-1].width += face.kerning(result[-1].char, char) * size
                result.append(Atom("char", char, style, face.width(char) * size, face.height * size, face.ascent * size))

        def visit(node, style: str | None) -> bool:
            add(node.text, style)
            if node.tag == _n("text:span") and not node.text and not len(node):
                face, size = self.face(style, paragraph)
                result.append(Atom("empty", "", style, 0, face.height * size, face.ascent * size))
            for child in node:
                face, size = self.face(style, paragraph)
                if child.tag == _n("text:span"):
                    if not visit(child, child.get(_n("text:style-name"))):
                        return False
                elif child.tag == _n("text:s"):
                    add(" " * int(child.get(_n("text:c"), "1")), style)
                elif child.tag in (_n("text:tab"), _n("text:line-break")):
                    kind = "tab" if child.tag == _n("text:tab") else "break"
                    result.append(Atom(kind, "", style, 0, face.height * size, face.ascent * size))
                else:
                    return False  # links and fields stay untouched
                add(child.tail, style)
            return True

        return result if visit(paragraph, None) else None

    def face(self, style: str | None, paragraph) -> tuple[fonts.Font, float]:
        text = self.props(paragraph.get(_n("text:style-name")), "text") | self.props(style, "text")
        family = text.get(_n("style:font-name")) or text.get(_n("fo:font-family")) or fonts.FALLBACK
        bold = text.get(_n("fo:font-weight")) in ("bold", "600", "700", "800", "900")
        italic = text.get(_n("fo:font-style")) in ("italic", "oblique")
        return fonts.get(family, bold, italic), _cm(text.get(_n("fo:font-size")), 18 * PT)

    @staticmethod
    def free(left: float, right: float, top: float, bottom: float, obstacles: list[Rect]) -> tuple[float, float] | None:
        spans = [(left, right)]
        for o in obstacles:
            if o.top < bottom and top < o.bottom:
                spans = [part for a, b in spans
                         for part in ((a, min(b, o.left)), (max(a, o.right), b)) if part[1] - part[0] > 0.01]
        best = max(spans, key=lambda s: s[1] - s[0], default=None)
        return best if best and best[1] - best[0] >= min(MIN_SEGMENT, right - left) else None

    def layout(self, box: Rect, paragraphs, obstacles: list[Rect], scale: float = 1.0, zoom: float = 1.0,
               strict: bool = False):
        """Flow paragraphs around obstacles.

        Returns the pieces of each paragraph, every line as (bottom, paragraph
        number, end position), and where the text ends.
        """
        y, previous_bottom, first = box.top, 0.0, True
        result, lines = [], []
        for number, paragraph in enumerate(paragraphs):
            atoms = self.atoms(paragraph)
            if zoom != 1:
                atoms = [replace(a, width=a.width * zoom, height=a.height * zoom) for a in atoms]
            props = self.props(paragraph.get(_n("text:style-name")), "paragraph")
            base_left = box.left + _cm(props.get(_n("fo:margin-left")))
            base_right = box.right - _cm(props.get(_n("fo:margin-right")))
            indent = _cm(props.get(_n("fo:text-indent")))
            spacing = props.get(_n("fo:line-height"), "100%")
            factor = float(spacing[:-1]) / 100 if spacing.endswith("%") else 1.0
            factor *= scale
            if not first:
                y += _cm(props.get(_n("fo:margin-top"))) + previous_bottom
            previous_bottom = _cm(props.get(_n("fo:margin-bottom")))
            pieces: list[Piece] = []
            pos, count = 0, len(atoms or [])
            while True:
                probe = atoms[pos].height if atoms and pos < count else (
                    lambda f: f[0].height * f[1])(self.face(None, paragraph))
                height = probe * factor
                skipped, guard = 0.0, 0
                while (span := self.free(base_left, base_right, y, y + height, obstacles)) is None and guard < 50:
                    below = min(o.bottom for o in obstacles if o.top < y + height and y < o.bottom)
                    if below + height > box.bottom + 0.1 and not strict:
                        break  # no room underneath: overlapping beats losing the text
                    skipped += below - y + 0.001
                    y, guard = below + 0.001, guard + 1
                left, right = span or (base_left, base_right)
                start = pos
                if atoms:
                    x = left + (indent if start == 0 else 0)
                    limit, last_break, tallest = right, None, 0.0
                    while pos < count:
                        atom = atoms[pos]
                        if atom.kind == "break":
                            pos += 1
                            break
                        width = atom.width
                        if atom.kind == "tab":
                            width = self.tab - ((x - left) % self.tab)
                        if x + width > limit + 0.005 and atom.char != " " and pos > start:
                            pos = last_break if last_break else pos
                            break
                        x += width
                        tallest = max(tallest, atom.height)
                        pos += 1
                        if atom.char in (" ", "-", "\u2013", "\u2014") or atom.kind == "tab":
                            last_break = pos
                    height = (max((a.height for a in atoms[start:pos]), default=probe)) * factor
                lines.append((y + height, number, pos))
                key = (round(left, 2), round(right, 2))
                if not pieces or skipped or key != (round(pieces[-1].left, 2), round(pieces[-1].right, 2)):
                    pieces.append(Piece(left, right, skipped))
                pieces[-1].atoms += (atoms or [])[start:pos]
                pieces[-1].lines += 1
                y += height
                first = False
                if pos >= count:
                    break
            result.append((paragraph, atoms, pieces, base_left, base_right))
        return result, lines, y

    def tighten(self, paragraphs, spacing: float, zoom: float) -> None:
        for paragraph in paragraphs:
            style = paragraph.get(_n("text:style-name"))
            current = self.props(style, "paragraph").get(_n("fo:line-height"), "100%")
            if current.endswith("%"):
                paragraph.set(_n("text:style-name"), self.derive(style, "paragraph", "paragraph", {
                    "fo:line-height": f"{float(current[:-1]) * spacing:.0f}%"}))
            if zoom == 1:
                continue
            for span in paragraph.iter(_n("text:span")):
                base = span.get(_n("text:style-name"))
                size = _cm(self.props(base, "text").get(_n("fo:font-size"))) / PT
                if size:
                    points = f"{size * zoom:.1f}pt"
                    span.set(_n("text:style-name"), self.derive(base, "text", "text", {
                        "fo:font-size": points, "style:font-size-asian": points, "style:font-size-complex": points}))

    def wrap_box(self, frame, box: Rect, obstacles: list[Rect]) -> None:
        text_box = frame.find(_n("draw:text-box"))
        paragraphs = list(text_box)
        if any(p.tag != _n("text:p") for p in paragraphs):
            return
        if any(self.atoms(p) is None for p in paragraphs):
            return
        # Our line breaks differ slightly from Publisher's, so text that filled
        # its box may now overflow. Tighten the line spacing to fit, then, only
        # if that is not enough, shrink the text a little: no words get lost.
        plan, _, end = self.layout(box, paragraphs, obstacles)
        if end > box.bottom + 0.05:
            for spacing, zoom in ((0.98, 1), (0.96, 1), (0.94, 1), (0.92, 1), (0.9, 1),
                                  (0.9, 0.96), (0.9, 0.92), (0.9, 0.88), (0.9, 0.84), (0.9, 0.8)):
                trial, _, end = self.layout(box, paragraphs, obstacles, spacing, zoom)
                if end <= box.bottom + 0.05:
                    self.tighten(paragraphs, spacing, zoom)
                    plan, _, _ = self.layout(box, paragraphs, obstacles)
                    break
        changed = False
        for paragraph, atoms, pieces, base_left, base_right in plan:
            if len(pieces) == 1 and not pieces[0].skip and abs(pieces[0].left - base_left) < 0.01 \
                    and abs(pieces[0].right - base_right) < 0.01:
                continue
            changed = True
            style = paragraph.get(_n("text:style-name"))
            props = self.props(style, "paragraph")
            parent, index = paragraph.getparent(), paragraph.getparent().index(paragraph)
            for i, piece in enumerate(pieces):
                top = (_cm(props.get(_n("fo:margin-top"))) if i == 0 else 0) + piece.skip
                bottom = _cm(props.get(_n("fo:margin-bottom"))) if i == len(pieces) - 1 else 0
                left = _cm(props.get(_n("fo:margin-left"))) + piece.left - base_left
                right = _cm(props.get(_n("fo:margin-right"))) + base_right - piece.right
                new = etree.Element(_n("text:p"))
                new.set(_n("text:style-name"), self.derive(style, "paragraph", "paragraph", {
                    "fo:margin-left": f"{left:.3f}cm", "fo:margin-right": f"{right:.3f}cm",
                    "fo:margin-top": f"{top:.3f}cm", "fo:margin-bottom": f"{bottom:.3f}cm",
                    "fo:text-indent": props.get(_n("fo:text-indent"), "0cm") if i == 0 else "0cm"}))
                self.write(new, piece.atoms, trim=i < len(pieces) - 1)
                parent.insert(index + i, new)
            parent.remove(paragraph)
        self.report.text_boxes_wrapped += changed

    @staticmethod
    def write(paragraph, atoms: list[Atom], trim: bool) -> None:
        atoms = list(atoms)
        while trim and atoms and (atoms[-1].char == " " or atoms[-1].kind == "break"):
            atoms.pop()
        span, style, last = None, object(), None
        for atom in atoms:
            if span is None or atom.style != style:
                span = etree.SubElement(paragraph, _n("text:span"))
                if atom.style:
                    span.set(_n("text:style-name"), atom.style)
                style, last = atom.style, None
            if atom.kind == "empty":
                continue
            if atom.kind != "char":
                last = etree.SubElement(span, _n("text:tab" if atom.kind == "tab" else "text:line-break"))
            elif atom.char == " ":
                last = etree.SubElement(span, _n("text:s"))
            elif last is None:
                span.text = (span.text or "") + atom.char
            else:
                last.tail = (last.tail or "") + atom.char

    def flow_links(self, frames: dict) -> None:
        """Share a story between its linked boxes instead of repeating it in each."""
        pages = {page: i for i, page in enumerate(self.content.iter(_n("draw:page")))}

        def reading_order(box) -> tuple:
            page = next(a for a in box.iterancestors() if a in pages)
            return pages[page], round(frames[box][0].left * 2), frames[box][0].top

        for boxes in self.links:
            if any(b not in frames for b in boxes):
                continue
            boxes.sort(key=reading_order)
            rest = list(boxes[0])
            if any(p.tag != _n("text:p") or self.atoms(p) is None for p in rest):
                continue
            shares = []
            for box in boxes[:-1]:
                inner, obstacles = frames[box]
                _, lines, _ = self.layout(inner, rest, obstacles, strict=True) if rest else (None, [], 0)
                fitting = 0
                while fitting < len(lines) and lines[fitting][0] <= inner.bottom + 0.05:
                    fitting += 1
                if fitting == len(lines):
                    shares.append(rest)
                    rest = []
                    continue
                if not fitting:
                    shares.append([])
                    continue
                _, number, position = lines[fitting - 1]
                atoms = self.atoms(rest[number])
                if position >= len(atoms):
                    shares.append(rest[:number + 1])
                    rest = rest[number + 1:]
                    continue
                style = rest[number].get(_n("text:style-name"))
                head, tail = etree.Element(_n("text:p")), etree.Element(_n("text:p"))
                head.set(_n("text:style-name"), style or "")
                tail.set(_n("text:style-name"), self.derive(style, "paragraph", "paragraph", {
                    "fo:text-indent": "0cm", "fo:margin-top": "0cm"}))
                self.write(head, atoms[:position], trim=True)
                self.write(tail, atoms[position:], trim=False)
                shares.append([*rest[:number], head])
                rest = [tail, *rest[number + 1:]]
            shares.append(rest)
            if not any(shares[1:]):
                continue  # it all fits in the first box: these are copies, not columns
            for box, share in zip(boxes, shares):
                for node in list(box):
                    box.remove(node)
                box.extend([copy.deepcopy(p) for p in share])
            self.report.linked_stories += 1

    def occupied(self, shape, area: Rect | None) -> Rect | None:
        """The area others must avoid: a caption may run past its own box."""
        box = shape.find(_n("draw:text-box"))
        if area is None or box is None or any(box in boxes for boxes in self.links):
            return area
        paragraphs = list(box)
        if any(p.tag != _n("text:p") or self.atoms(p) is None for p in paragraphs):
            return area
        inner = Rect(area.left + 0.1, area.top + 0.1, area.right - 0.1, area.bottom - 0.1)
        end = self.layout(inner, paragraphs, [])[2] + 0.1
        return replace(area, bottom=max(area.bottom, min(end, area.bottom + 1.5)))

    def wrap_text(self, skip: set) -> None:
        kinds = (_n("draw:polygon"), _n("draw:frame"), _n("draw:path"), _n("draw:rect"),
                 _n("draw:custom-shape"), _n("draw:ellipse"))
        frames: dict = {}  # text box -> (area for text, obstacles)
        crowded = []
        for page in self.content.iter(_n("draw:page")):
            shapes = [s for s in page.iter(*kinds) if s not in skip]
            rects = [self.rect(s) for s in shapes]
            solid = [r is not None and self.solid(s) for s, r in zip(shapes, rects)]
            taken = [self.occupied(s, r) for s, r in zip(shapes, rects)]
            for i, (shape, area) in enumerate(zip(shapes, rects)):
                if area is None or shape.find(_n("draw:text-box")) is None or not "".join(shape.itertext()).strip():
                    continue
                graphic = self.props(shape.get(_n("draw:style-name")), "graphic")
                inner = Rect(area.left + _cm(graphic.get(_n("fo:padding-left"))), area.top + _cm(graphic.get(_n("fo:padding-top"))),
                             area.right - _cm(graphic.get(_n("fo:padding-right"))), area.bottom - _cm(graphic.get(_n("fo:padding-bottom"))))
                gap = 36576 / EMU
                obstacles = []
                for j in range(i + 1, len(shapes)):
                    other = taken[j]
                    if not solid[j] or not area.overlaps(other):
                        continue
                    if other.left <= area.left + 0.3 and other.right >= area.right - 0.3 \
                            and other.top <= area.top + 0.3 and other.bottom >= area.bottom - 0.3:
                        continue  # fully covered: deliberate layering, nowhere to flow
                    obstacles.append(Rect(other.left - gap, other.top - gap, other.right + gap, other.bottom + gap))
                # A small text box lying entirely within this one must stay readable.
                for j in range(i):
                    other = taken[j]
                    if solid[j] and shapes[j].find(_n("draw:text-box")) is not None \
                            and other.left >= area.left - 0.1 and other.right <= area.right + 0.1 \
                            and other.top > area.top + 0.5 and other.bottom <= area.bottom + 0.1:
                        obstacles.append(other)
                box = shape.find(_n("draw:text-box"))
                frames[box] = (inner, obstacles)
                if obstacles or any(solid[j] and rects[j].overlaps(area) for j in range(i)):
                    crowded.append(shape)
        self.flow_links(frames)
        linked = {b for boxes in self.links for b in boxes}
        for box in frames:
            shape = box.getparent()
            if shape in crowded or box in linked:
                self.wrap_box(shape, *frames[box])

    def save(self, target: Path) -> None:
        self.files["content.xml"] = etree.tostring(self.content, xml_declaration=True, encoding="UTF-8")
        self.files["styles.xml"] = etree.tostring(self.styles_doc, xml_declaration=True, encoding="UTF-8")
        self.files["META-INF/manifest.xml"] = etree.tostring(self.manifest, xml_declaration=True, encoding="UTF-8")
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("mimetype", self.files["mimetype"], zipfile.ZIP_STORED)
            for name, data in self.files.items():
                if name != "mimetype" and not name.endswith("/"):
                    archive.writestr(name, data)


def repair(odg: Path, pub: Path, target: Path) -> Report:
    work = _Repair(odg, pub)
    work.restore_heights()
    numbers = work.fix_page_numbers()
    work.fix_pictures()
    work.rebuild_text()
    work.wrap_text(numbers)
    work.save(target)
    work.report.tab = work.tab
    return work.report
