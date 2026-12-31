"""What the converter knows about file types: names, groups and detection."""
from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

import olefile


@dataclass(frozen=True)
class Format:
    ext: str
    name: str
    group: str


_GROUPS = {
    "Publisher": {"pub": "Microsoft Publisher"},
    "Document": {
        "pdf": "PDF document", "docx": "Word document", "doc": "Word 97-2003 document",
        "docm": "Word macro document", "dotx": "Word template", "dot": "Word 97-2003 template",
        "odt": "OpenDocument text", "ott": "OpenDocument template", "rtf": "Rich text",
        "txt": "Plain text", "html": "Web page", "md": "Markdown", "rst": "reStructuredText",
        "tex": "LaTeX", "org": "Org mode", "ipynb": "Jupyter notebook",
        "wps": "Microsoft Works document", "wpd": "WordPerfect document", "pages": "Apple Pages",
        "hwp": "Hangul document", "abw": "AbiWord document", "lwp": "Lotus Word Pro",
        "xps": "XPS document",
    },
    "Spreadsheet": {
        "xlsx": "Excel workbook", "xls": "Excel 97-2003 workbook", "xlsm": "Excel macro workbook",
        "ods": "OpenDocument spreadsheet", "csv": "Comma-separated values",
        "tsv": "Tab-separated values", "numbers": "Apple Numbers",
    },
    "Presentation": {
        "pptx": "PowerPoint presentation", "ppt": "PowerPoint 97-2003", "ppsx": "PowerPoint show",
        "pps": "PowerPoint 97-2003 show", "odp": "OpenDocument presentation", "key": "Apple Keynote",
    },
    "E-book": {
        "epub": "EPUB e-book", "mobi": "Mobipocket e-book", "azw3": "Kindle e-book",
        "azw": "Kindle e-book (older)", "fb2": "FictionBook", "lit": "Microsoft Reader",
        "pdb": "Palm e-book", "cbz": "Comic book",
    },
    "Image": {
        "jpg": "JPEG image", "png": "PNG image", "webp": "WebP image", "gif": "GIF image",
        "tiff": "TIFF image", "bmp": "Bitmap image", "heic": "iPhone photo (HEIC)",
        "avif": "AVIF image", "ico": "Windows icon", "psd": "Photoshop image", "tga": "Targa image",
    },
    "Drawing": {
        "svg": "SVG vector drawing", "odg": "OpenDocument drawing", "vsd": "Visio drawing",
        "vsdx": "Visio drawing", "cdr": "CorelDRAW drawing", "wmf": "Windows metafile",
        "emf": "Enhanced metafile", "eps": "Encapsulated PostScript",
    },
    "Video": {
        "mp4": "MP4 video", "mov": "Apple QuickTime video", "mkv": "Matroska video", "webm": "WebM video", "avi": "AVI video",
        "wmv": "Windows Media video", "mpg": "MPEG video", "m4v": "iTunes video", "flv": "Flash video",
        "ts": "Camera or TV recording", "3gp": "Older phone video", "ogv": "Ogg video",
    },
    "Audio": {
        "mp3": "MP3 audio", "wav": "Wave audio", "m4a": "Apple audio", "aac": "AAC audio", "flac": "FLAC, lossless audio",
        "ogg": "Ogg Vorbis audio", "opus": "Opus audio", "wma": "Windows Media audio", "aiff": "AIFF audio",
        "amr": "Phone voice recording",
    },
}

FORMATS = {ext: Format(ext, name, group) for group, items in _GROUPS.items() for ext, name in items.items()}
ALIASES = {"jpeg": "jpg", "jpe": "jpg", "jfif": "jpg", "tif": "tiff", "htm": "html", "xhtml": "html",
           "markdown": "md", "text": "txt", "log": "txt", "heif": "heic", "latex": "tex", "tab": "tsv",
           "mpeg": "mpg", "mpe": "mpg", "vob": "mpg", "mts": "ts", "m2ts": "ts", "aif": "aiff", "aifc": "aiff", "3g2": "3gp",
           "oga": "ogg", "wave": "wav", "m4b": "m4a", "divx": "avi", "qt": "mov", "prc": "mobi", "oxps": "xps", "dib": "bmp"}

_OLE_STREAMS = [  # first match wins; Publisher files may embed the others
    ("Quill", "pub"), ("WordDocument", "doc"), ("Workbook", "xls"), ("Book", "xls"),
    ("PowerPoint Document", "ppt"), ("VisioDocument", "vsd"), ("MatOST", "wps"), ("CONTENTS", "wps"),
]
_OLE_FAMILY = {"doc": {"dot"}, "ppt": {"pps"}}
_ZIP_FAMILY = {"docx": {"docm", "dotx"}, "xlsx": {"xlsm"}, "pptx": {"ppsx"}, "odt": {"ott"}}
_ODF = {"text": "odt", "spreadsheet": "ods", "presentation": "odp", "graphics": "odg"}
_TEXTUAL = {"txt", "html", "md", "rst", "tex", "org", "ipynb", "csv", "tsv", "svg", "fb2", "abw", "rtf"}


def by_name(filename: str) -> str | None:
    ext = Path(filename).suffix.lower().lstrip(".")
    ext = ALIASES.get(ext, ext)
    return ext if ext in FORMATS else None


def detect(path: Path, filename: str | None = None) -> str | None:
    """Identify a file by its content, using the name only to settle ties."""
    named = by_name(filename or path.name)
    with path.open("rb") as handle:
        head = handle.read(4096)
    if not head:
        return None

    def family(found: str, table: dict) -> str:
        return named if named in table.get(found, ()) else found

    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        try:
            with olefile.OleFileIO(str(path)) as ole:
                top = {entry[0] for entry in ole.listdir(streams=True, storages=True)}
        except Exception:
            return named
        for stream, ext in _OLE_STREAMS:
            if stream in top:
                return family(ext, _OLE_FAMILY)
        return named
    if head.startswith(b"PK\x03\x04"):
        return family(_zip_kind(path) or named or "", _ZIP_FAMILY) or None
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    signatures = [
        (b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png"), (b"GIF8", "gif"), (b"BM", "bmp"),
        (b"II*\x00", "tiff"), (b"MM\x00*", "tiff"), (b"8BPS", "psd"), (b"\x00\x00\x01\x00", "ico"),
        (b"\xd7\xcd\xc6\x9a", "wmf"), (b"%!PS", "eps"), (b"\xc5\xd0\xd3\xc6", "eps"),
        (b"ITOLITLS", "lit"), (b"\xffWPC", "wpd"),
    ]
    for magic, ext in signatures:
        if head.startswith(magic):
            return ext
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] == b"RIFF" and head[8:11] == b"CDR":
        return "cdr"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"avif", b"avis"):
            return "avif"
        if brand in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"):
            return "heic"
        if brand[:3] in (b"M4A", b"M4B") or named == "m4a":  # many programs label songs as video
            return "m4a"
        if brand[:2] == b"qt":
            return "mov"
        if brand[:3] in (b"3gp", b"3g2"):
            return "3gp"
        return named if named in ("m4v", "mov", "3gp") else "mp4"
    media = _media_kind(head, named)
    if media:
        return media
    if head[40:44] == b" EMF":
        return "emf"
    if head[60:68] in (b"BOOKMOBI", b"TEXtREAd"):
        return named if named in ("azw3", "azw", "mobi") else "mobi"
    if named == "pdb":  # Windows programs come with .pdb files too, which are something else
        return None
    if b"\x00" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return named if named not in _TEXTUAL else None
    # Plain text of some kind: the name knows best, then the opening tag.
    if named in _TEXTUAL:
        return named
    start = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if start.startswith((b"<!doctype html", b"<html")):
        return "html"
    if b"<svg" in start:
        return "svg"
    if b"<fictionbook" in start:
        return "fb2"
    return named or "txt"


def _media_kind(head: bytes, named: str | None) -> str | None:
    """Older video and audio files, by the way they begin."""
    if head[:4] == b"RIFF":
        return {b"AVI ": "avi", b"WAVE": "wav"}.get(head[8:12])
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip") and named in ("mov", "mp4", "m4v"):
        return "mov"
    if head.startswith(b"\x1aE\xdf\xa3"):
        return "webm" if b"webm" in head[:64] else "mkv"
    if head.startswith(b"OggS"):
        return "ogv" if b"theora" in head else "opus" if b"OpusHead" in head else "ogg"
    if head.startswith(bytes.fromhex("3026b2758e66cf11")):
        return named if named in ("wma", "wmv") else "wmv"
    if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    for magic, ext in ((b"fLaC", "flac"), (b"FLV\1", "flv"), (b"#!AMR", "amr"), (b"\0\0\1\xba", "mpg"), (b"\0\0\1\xb3", "mpg")):
        if head.startswith(magic):
            return ext
    if head.startswith(b"ID3"):
        return named if named in ("aac", "flac") else "mp3"
    if head[0] == 0xFF and len(head) > 3:
        if head[1] & 0xF6 == 0xF0:
            return "aac"
        if head[1] in (0xFB, 0xFA, 0xF3, 0xF2, 0xE3, 0xE2) and head[2] >> 4 not in (0, 15) and head[2] >> 2 & 3 != 3:
            return "mp3"
    for size, first in ((188, 0), (192, 4)):  # broadcast and camera recordings: a mark at every packet
        if all(head[first + n * size:first + n * size + 1] == b"G" for n in range(8)):
            return "ts"
    return None


def _zip_kind(path: Path) -> str | None:
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "mimetype" in names and archive.getinfo("mimetype").file_size < 200:
                kind = archive.read("mimetype").decode("ascii", "replace").strip()
                if kind == "application/epub+zip":
                    return "epub"
                for word, ext in _ODF.items():
                    if kind.startswith("application/vnd.oasis.opendocument." + word):
                        return ext
    except (zipfile.BadZipFile, OSError):
        return None
    for folder, ext in (("word/", "docx"), ("xl/", "xlsx"), ("ppt/", "pptx"), ("visio/", "vsdx")):
        if any(n.startswith(folder) for n in names):
            return ext
    if any(n.lower().endswith((".fdseq", ".fpage")) for n in names):
        return "xps"
    images = [n for n in names if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))]
    if images and len(images) >= len([n for n in names if not n.endswith("/")]) - 1 and path.suffix.lower() == ".cbz":
        return "cbz"
    return None
