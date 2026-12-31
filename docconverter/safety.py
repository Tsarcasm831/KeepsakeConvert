"""Guards against hostile documents."""
from __future__ import annotations

import re
import zipfile
from pathlib import Path
from urllib.parse import unquote

from lxml import etree, html

from .engines import ConversionError

MAX_ENTRIES = 50_000
MAX_EXPANDED = 4 * 1024 ** 3
MAX_PART = 512 * 1024 ** 2   # no honest XML part or picture is this large
SUSPICIOUS = 200 * 1024 ** 2  # below this, any compression ratio is harmless
MAX_RATIO = 100

# Converted pages may show pictures and styles they carry, but never run or load anything.
PAGE_POLICY = ('<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; '
               'style-src \'unsafe-inline\' data:; font-src data:; media-src data:; form-action \'none\'; base-uri \'none\'">')


def check_archive(path: Path) -> None:
    """Refuse zip-based documents built to fill the memory or disk when opened."""
    if not zipfile.is_zipfile(path):
        return
    try:
        with zipfile.ZipFile(path) as archive:
            parts = archive.infolist()
    except (zipfile.BadZipFile, ValueError, OverflowError) as error:
        raise ConversionError("This file could not be read. It may be damaged.") from error
    expanded = sum(p.file_size for p in parts)
    packed = max(sum(p.compress_size for p in parts), 1)
    if (len(parts) > MAX_ENTRIES or expanded > MAX_EXPANDED or any(p.file_size > MAX_PART for p in parts)
            or (expanded > SUSPICIOUS and expanded / packed > MAX_RATIO)):
        raise ConversionError("This file expands to an unreasonable size, so it was not opened.")


def lock_down_page(path: Path) -> None:
    """Stop a converted web page from running scripts found in the original."""
    page = path.read_bytes()
    head = re.search(rb"<head\b[^>]*>", page[:200_000], re.I)
    at = head.end() if head else (m.end() if (m := re.match(rb"\s*<!doctype[^>]*>", page, re.I)) else 0)
    path.write_bytes(page[:at] + PAGE_POLICY.encode() + page[at:])


# --- links to the outside ------------------------------------------------------
#
# Merely opening \\\\server\\share\\picture.png makes Windows sign in to that server, so
# nothing a document wants loaded from elsewhere may reach the engines.

_LOADS = {"src", "srcset", "data", "poster", "background", "code", "codebase", "archive", "lowsrc", "dynsrc", "longdesc",
          "manifest", "profile", "classid", "cite", "action", "formaction", "ping"}
_ACTIVE = {"script", "iframe", "frame", "frameset", "object", "embed", "applet", "base", "noscript"}
_CLICKABLE = {"http", "https", "mailto", "tel"}
_MARKUP = (".html", ".htm", ".xhtml", ".xml", ".svg", ".opf", ".ncx", ".rels", ".css")
KINDS = {"html", "svg", "fb2", "rtf", "docx", "docm", "dotx", "xlsx", "xlsm", "pptx", "ppsx", "odt", "ott", "ods", "odp",
          "odg", "epub", "vsdx"}

SHOWN = {"html", "svg", "epub", "fb2"}  # results that a browser or e-book reader could run something from

def _local(name) -> str:
    return name.rsplit("}", 1)[-1].lower() if isinstance(name, str) else ""


def scheme_of(url: str) -> str:
    """The scheme of a link; "outside" for network paths; "" for one inside the document."""
    for _ in range(5):  # it may be encoded more than once
        url, before = unquote(url), url
        if url == before:
            break
    url = re.sub(r"[\x00-\x20\x7f-\xa0\u200b-\u200f\u2028\u2029\ufeff]", "", url).replace("\\", "/")
    if url.startswith("//"):
        return "outside"
    match = re.match(r"([A-Za-z][A-Za-z0-9+.\-]*):", url)
    return match[1].lower() if match else ""


def _clean_css(css: str) -> str:
    plain = re.sub(r"\\([0-9a-fA-F]{1,6})\s?", lambda m: chr(min(int(m[1], 16), 0x10FFFF)), css)
    plain = re.sub(r"/\*.*?\*/", "", plain, flags=re.S)
    if not re.search(r"url\s*\(|@import|image-set|expression\s*\(", plain, re.I):
        return css
    plain = re.sub(r"@import[^;]*;?|expression\s*\(", "", plain, flags=re.I)

    def link(match) -> str:
        return match[0] if scheme_of(match[1].strip(" \t\r\n\"'")) in ("", "data") else "none"
    return re.sub(r"url\s*\(([^)]*)\)", link, plain, flags=re.I)


def _clean_tree(root, alone: bool) -> bool:
    """Remove outside and active content. alone: the file has no companions to load."""
    changed = False
    for node in list(root.iter()):
        tag = _local(node.tag)
        if not tag:
            if node.tag is etree.ProcessingInstruction or node.tag is etree.Entity:
                parent = node.getparent()
                if parent is not None and "stylesheet" in str(getattr(node, "target", "")):
                    parent.remove(node)
                    changed = True
            continue
        refresh = tag == "meta" and "refresh" in (node.get("http-equiv") or "").lower()
        if (tag in _ACTIVE and "opendocument" not in str(node.tag)) or refresh:
            parent = node.getparent()
            if parent is not None:
                if node.tail:
                    previous = node.getprevious()
                    if previous is not None:
                        previous.tail = (previous.tail or "") + node.tail
                    else:
                        parent.text = (parent.text or "") + node.tail
                parent.remove(node)
                changed = True
                continue
        if tag == "style" and node.text and "opendocument" not in str(node.tag):
            css = _clean_css(node.text)
            changed, node.text = changed or css != node.text, css
        for name, value in list(node.attrib.items()):
            key, scheme = _local(name), ""
            if key.startswith("on") and len(key) > 3 and "}" not in name:
                bad = True
            elif key == "style" and "}" not in name:
                css = _clean_css(value)
                if css != value:
                    node.set(name, css)
                    changed = True
                continue
            elif key == "srcset":
                bad = any(scheme_of(part.strip()) not in ("", "data") for part in value.split(",")) or alone
            elif key == "href" and tag in ("a", "area"):
                bad = scheme_of(value) not in ("", *_CLICKABLE) or (alone and not scheme_of(value) and not value.strip().startswith("#"))
            elif key == "href" or key in _LOADS:
                scheme = scheme_of(value)
                bad = scheme not in ("", "data") or (alone and not scheme and not value.strip().startswith("#"))
            else:
                bad = False
            if bad:
                if "opendocument" in str(node.tag):
                    node.set(name, "")  # the attribute itself is required there
                else:
                    del node.attrib[name]
                changed = True
    return changed


def _clean_relationships(root) -> bool:
    changed = False
    for node in root.iter("{*}Relationship"):
        if (node.get("TargetMode") or "").lower() != "external":
            continue
        clickable = (node.get("Type") or "").endswith("/hyperlink") and scheme_of(node.get("Target") or "") in _CLICKABLE
        if not clickable:
            node.set("Target", "about:blank")
            changed = True
    return changed


def _parser():
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=True)


def _clean_part(name: str, data: bytes) -> bytes:
    lower = name.lower()
    if lower.endswith(".css"):
        text = data.decode("utf-8", "replace")
        css = _clean_css(text)
        return data if css == text else css.encode()
    try:
        root = etree.fromstring(data, _parser())
    except (etree.XMLSyntaxError, ValueError):
        if not lower.endswith((".html", ".htm", ".xhtml")):
            return data
        try:
            root = html.document_fromstring(data)
        except (etree.ParserError, etree.XMLSyntaxError, ValueError):
            return b"<html></html>"
        return html.tostring(root, encoding="utf-8", doctype="<!DOCTYPE html>") if _clean_tree(root, False) else data
    changed = _clean_relationships(root) if lower.endswith(".rels") else _clean_tree(root, False)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8") if changed else data


def disarm(path: Path, kind: str, folder: Path) -> Path:
    """Return the document without outside links or scripts: itself if it had none."""
    if kind not in KINDS:
        return path
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            new = {}
            for item in archive.infolist():
                if item.filename.lower().endswith(_MARKUP):
                    data = archive.read(item)
                    clean = _clean_part(item.filename, data)
                    if clean is not data:
                        new[item.filename] = clean
            if not new:
                return path
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as result:
                for item in archive.infolist():
                    result.writestr(item, new[item.filename] if item.filename in new else archive.read(item))
        return target
    data = path.read_bytes()
    if kind == "html":
        try:
            root = html.document_fromstring(data)
        except (etree.ParserError, etree.XMLSyntaxError, ValueError) as error:
            raise ConversionError("This web page could not be read. It may be empty or damaged.") from error
        if not _clean_tree(root, True):
            return path
        target.write_bytes(html.tostring(root, encoding="utf-8", doctype="<!DOCTYPE html>", include_meta_content_type=True))
        return target
    if kind in ("svg", "fb2"):
        try:
            root = etree.fromstring(data, _parser())
        except (etree.XMLSyntaxError, ValueError):
            try:  # tolerate sloppy files, but never pass them on unchecked
                root = etree.fromstring(data, etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=True))
            except (etree.XMLSyntaxError, ValueError):
                root = None
            if root is None:
                raise ConversionError("This file could not be read. It may be damaged.") from None
        _clean_tree(root, kind == "svg")
        target.write_bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8"))  # also drops any DTD
        return target
    if kind == "rtf":
        clean = re.sub(rb"(?i)INCLUDE(PICTURE|TEXT)|\bDDE(AUTO)?\b|\\objautlink|\\objlink", b"REMOVED", data)
        if clean != data:
            target.write_bytes(clean)
            return target
    return path
