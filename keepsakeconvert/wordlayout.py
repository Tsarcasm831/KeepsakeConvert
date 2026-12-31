"""Turn a drawing (ODG) into a word-processor document (ODT) with the same pages.

Going through PDF would guess at paragraphs and lose text beside pictures. Here
every text box, picture and shape is carried over as it is, anchored to its own
page, so the text stays editable and nothing moves.
"""
from __future__ import annotations

import copy
import zipfile
from pathlib import Path

from lxml import etree

from .pubfix import _NS, _cm

NS = {**_NS, "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
      "presentation": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"}
_KIND = {"paragraph": ("paragraph", "text"), "text": ("text",)}
_POSITION = {
    "style:wrap": "run-through", "style:run-through": "foreground", "style:number-wrapped-paragraphs": "no-limit",
    "style:vertical-pos": "from-top", "style:vertical-rel": "page",
    "style:horizontal-pos": "from-left", "style:horizontal-rel": "page", "style:flow-with-text": "false",
}


def _n(name: str) -> str:
    prefix, local = name.split(":")
    return f"{{{NS[prefix]}}}{local}"


class _Builder:
    def __init__(self, odg: Path):
        with zipfile.ZipFile(odg) as archive:
            self.files = {i.filename: archive.read(i) for i in archive.infolist() if not i.is_dir()}
        parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
        self.content = etree.fromstring(self.files["content.xml"], parser)
        self.styles = etree.fromstring(self.files["styles.xml"], parser)
        self.named = {s.get(_n("style:name")): s for doc in (self.styles, self.content) for s in doc.iter(_n("style:style"))}
        self.auto = self.content.find(_n("office:automatic-styles"))
        self.images = {f.get(_n("draw:name")): f.get(_n("xlink:href")) for f in self.styles.iter(_n("draw:fill-image"))}
        self.made: dict[tuple, str] = {}
        self.order = 0
        self.page = 0

    def props(self, name: str | None, kind: str) -> tuple[dict, list]:
        chain = []
        while name in self.named and self.named[name] not in chain:
            chain.append(self.named[name])
            name = self.named[name].get(_n("style:parent-style-name"))
        merged, children = {}, []
        for style in reversed(chain):
            node = style.find(_n(f"style:{kind}-properties"))
            if node is not None:
                merged.update(node.attrib)
                children = list(node) or children
        return merged, children

    def add_style(self, family: str, parts: dict[str, tuple[dict, list]], **extra: str) -> str:
        key = (family, tuple(sorted(extra.items())),
               tuple((k, tuple(sorted(a.items())), b"".join(etree.tostring(c) for c in ch)) for k, (a, ch) in parts.items()))
        if key not in self.made:
            name = self.made[key] = f"wl{len(self.made) + 1}"
            style = self.named[name] = etree.SubElement(self.auto, _n("style:style"))
            style.set(_n("style:name"), name)
            style.set(_n("style:family"), family)
            for attribute, value in extra.items():
                style.set(_n("style:" + attribute.replace("_", "-")), value)
            for kind, (attributes, children) in parts.items():
                node = etree.SubElement(style, _n(f"style:{kind}-properties"), attributes)
                node.extend(copy.deepcopy(c) for c in children)
        return self.made[key]

    def text(self, container, *outer: str | None) -> None:
        """Drawing text inherits from its shape; Writer needs that spelled out."""
        for paragraph in container.iter(_n("text:p"), _n("text:h")):
            parts = {}
            for kind in _KIND["paragraph"]:
                merged, children = {}, []
                for name in (*outer, paragraph.get(_n("text:style-name"))):
                    attributes, inner = self.props(name, kind)
                    merged.update(attributes)
                    children = inner or children
                parts[kind] = (merged, children)
            if not "".join(paragraph.itertext()).strip():
                # A blank line is as tall as the text it would hold. Word export
                # forgets that for empty lines, so give it a space of that size.
                spans = list(paragraph.iter(_n("text:span")))
                for span in spans:
                    parts["text"][0].update(self.props(span.get(_n("text:style-name")), "text")[0])
                if not any(c.tag in (_n("text:s"), _n("text:tab"), _n("text:line-break")) for c in paragraph.iter()):
                    for child in list(paragraph):
                        paragraph.remove(child)
                    space = etree.SubElement(paragraph, _n("text:span"))
                    space.set(_n("text:style-name"), self.add_style("text", {"text": parts["text"]}))
                    etree.SubElement(space, _n("text:s"))
            paragraph.set(_n("text:style-name"), self.add_style("paragraph", parts))

    def flatten(self, nodes) -> list:
        """Ungroup shapes, and fold a plain backing rectangle into the text box on top of it."""
        flat = []
        for node in nodes:
            flat += self.flatten(list(node)) if node.tag == _n("draw:g") else [node]
        result = []
        for node in flat:
            under = result[-1] if result else None
            if under is not None and self.backs(under, node):
                look, own = (self.props(n.get(_n("draw:style-name")), "graphic")[0] for n in (under, node))
                changes = {k: v for k, v in look.items() if k.split("}")[1].startswith(("fill", "stroke", "opacity"))}
                node.set(_n("draw:style-name"), self.add_style("graphic", {"graphic": ({**own, **changes}, [])},
                                                               parent_style_name=node.get(_n("draw:style-name"), "")))
                result.pop()
            result.append(node)
        return result

    def backs(self, under, node) -> bool:
        if (under.tag != _n("draw:polygon") or node.tag != _n("draw:frame") or node.find(_n("draw:text-box")) is None
                or "".join(under.itertext()).strip() or under.get(_n("draw:transform")) or node.get(_n("draw:transform"))
                or not self.upright(under)):
            return False
        look, own = (self.props(n.get(_n("draw:style-name")), "graphic")[0] for n in (under, node))
        return (look.get(_n("draw:fill")) in ("solid", "none") and own.get(_n("draw:fill")) == "none"
                and own.get(_n("draw:stroke")) == "none"
                and all(abs(_cm(under.get(_n(k))) - _cm(node.get(_n(k)))) < 0.06 for k in ("svg:x", "svg:y", "svg:width", "svg:height")))

    def shape(self, node, paragraph) -> None:
        # Pages are fixed, so write the number itself: Word export drops the field.
        for number in list(node.iter(_n("text:page-number"))):
            plain = etree.Element(_n("text:span"))
            plain.text, plain.tail = str(self.page), number.tail
            number.getparent().replace(number, plain)
        if not isinstance(node.tag, str) or not node.tag.startswith("{" + NS["draw"]) or node.tag == _n("draw:page-thumbnail"):
            return
        graphic, _ = self.props(node.get(_n("draw:style-name")), "graphic")
        self.text(node, node.get(_n("draw:style-name")), node.get(_n("draw:text-style-name")))
        graphic.update({_n(k): v for k, v in _POSITION.items()})
        transformed = node.get(_n("draw:transform"))
        image = self.images.get(graphic.get(_n("draw:fill-image-name"))) if graphic.get(_n("draw:fill")) == "bitmap" else None
        if node.tag == _n("draw:polygon") and image and graphic.get(_n("style:repeat")) == "stretch" and self.upright(node):
            frame = etree.Element(_n("draw:frame"))
            for key in ("svg:width", "svg:height", "svg:x", "svg:y", "draw:transform"):
                if node.get(_n(key)):
                    frame.set(_n(key), node.get(_n(key)))
            picture = etree.SubElement(frame, _n("draw:image"))
            for key, value in (("xlink:href", image), ("xlink:type", "simple"), ("xlink:show", "embed"), ("xlink:actuate", "onLoad")):
                picture.set(_n(key), value)
            graphic = {k: v for k, v in graphic.items() if not k.startswith("{" + NS["draw"])}
            node = frame
        elif node.tag == _n("draw:frame") and node.find(_n("draw:text-box")) is not None:
            box = node.find(_n("draw:text-box"))
            if transformed:  # Writer cannot turn a text frame, but it can turn a shape
                turned = etree.Element(_n("draw:custom-shape"), node.attrib)
                turned.extend(list(box))
                geometry = etree.SubElement(turned, _n("draw:enhanced-geometry"))
                geometry.set(_n("svg:viewBox"), "0 0 21600 21600")
                geometry.set(_n("draw:type"), "rectangle")
                geometry.set(_n("draw:enhanced-path"), "M 0 0 L 21600 0 21600 21600 0 21600 0 0 Z N")
                node = turned
            else:
                box.attrib.pop(_n("fo:min-height"), None)
                if graphic.get(_n("draw:fill")) == "solid" and graphic.get(_n("draw:fill-color")):
                    graphic[_n("fo:background-color")] = graphic[_n("draw:fill-color")]
                if graphic.get(_n("draw:stroke"), "none") != "none":
                    width = graphic.get(_n("svg:stroke-width"), "0.02cm")
                    width = width if _cm(width) else "0.02cm"
                    graphic[_n("fo:border")] = f"{width} solid {graphic.get(_n('svg:stroke-color'), '#000000')}"
                else:
                    graphic[_n("fo:border")] = "none"
                graphic.pop(_n("fo:min-height"), None)
                graphic.pop(_n("fo:min-width"), None)
        for key in ("draw:layer", "draw:text-style-name", "draw:id"):
            node.attrib.pop(_n(key), None)
        node.set(_n("draw:style-name"), self.add_style("graphic", {"graphic": (graphic, [])}))
        node.set(_n("text:anchor-type"), "paragraph")
        node.set(_n("draw:z-index"), str(self.order))
        self.order += 1
        node.set(_n("draw:name"), f"Object {self.order}")
        paragraph.append(node)

    @staticmethod
    def upright(node) -> bool:
        """Is this polygon simply a rectangle filling its own box?"""
        try:
            points = {tuple(float(v) for v in p.split(",")) for p in node.get(_n("draw:points"), "").split()}
            box = [float(v) for v in node.get(_n("svg:viewBox"), "").split()]
        except ValueError:
            return False
        if len(points) != 4 or len(box) != 4:
            return False
        near = lambda a, b: abs(a - b) <= max(box[2], box[3]) * 0.002 + 1
        return all((near(x, box[0]) or near(x, box[0] + box[2])) and (near(y, box[1]) or near(y, box[1] + box[3])) for x, y in points)

    def build(self, target: Path) -> None:
        body = self.content.find(_n("office:body"))
        pages = list(self.content.iter(_n("draw:page")))
        masters = {m.get(_n("style:name")): m for m in self.styles.iter(_n("style:master-page"))}
        holder = self.styles.find(_n("office:master-styles"))
        body.clear()
        text = etree.SubElement(body, _n("office:text"))
        layouts: dict[str, str] = {}
        for self.page, page in enumerate(pages, 1):
            master = masters.get(page.get(_n("draw:master-page-name")))
            layout = master.get(_n("style:page-layout-name")) if master is not None else ""
            if layout not in layouts:
                layouts[layout] = f"Sheet{len(layouts) + 1}"
            blank = ({_n("fo:margin"): "0cm", _n("fo:line-height"): "0.05cm"}, [])
            small = ({_n("fo:font-size"): "2pt"}, [])
            style = self.add_style("paragraph", {"paragraph": blank, "text": small}, master_page_name=layouts[layout])
            paragraph = etree.SubElement(text, _n("text:p"))
            paragraph.set(_n("text:style-name"), style)
            backdrop = [copy.deepcopy(n) for n in master if not n.get(_n("presentation:class"))] if master is not None else []
            for node in self.flatten([*backdrop, *page]):
                self.shape(node, paragraph)
        for old in list(holder):
            holder.remove(old)
        for layout, name in layouts.items():
            sheet = etree.SubElement(holder, _n("style:master-page"))
            sheet.set(_n("style:name"), name)
            sheet.set(_n("style:page-layout-name"), layout)
        for style in self.auto.iter(_n("style:style")):
            if style.get(_n("style:family")) == "graphic":
                style.attrib.pop(_n("style:parent-style-name"), None)  # already written out in full
        for tree in (self.content, self.styles):  # drawing-only styles mean nothing in Writer
            for style in list(tree.iter(_n("style:style"))):
                if style.get(_n("style:family")) in ("drawing-page", "presentation") or (
                        style.get(_n("style:family")) == "graphic" and not style.get(_n("style:name")).startswith("wl")):
                    style.getparent().remove(style)
        kind = "application/vnd.oasis.opendocument.text"
        manifest = self.files["META-INF/manifest.xml"].replace(b"application/vnd.oasis.opendocument.graphics", kind.encode())
        write = lambda tree: etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
        self.files |= {"content.xml": write(self.content), "styles.xml": write(self.styles), "META-INF/manifest.xml": manifest}
        self.files.pop("settings.xml", None)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("mimetype", kind, zipfile.ZIP_STORED)
            for name, data in self.files.items():
                if name != "mimetype":
                    archive.writestr(name, data)


def odg_to_odt(odg: Path, target: Path) -> Path:
    _Builder(odg).build(target)
    return target


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def size_paragraph_marks(docx: Path) -> None:
    """Give paragraph marks inside text boxes the format of their line.

    LibreOffice leaves them blank, and Word then makes small lines too tall.
    """
    with zipfile.ZipFile(docx) as archive:
        items = [(i, archive.read(i)) for i in archive.infolist()]
    changed = False
    for index, (info, data) in enumerate(items):
        if info.filename != "word/document.xml" or b"txbxContent" not in data:
            continue
        tree = etree.fromstring(data, etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True))
        for content in tree.iter(_W + "txbxContent"):
            for paragraph in content.iter(_W + "p"):
                formats = paragraph.findall(f"{_W}r/{_W}rPr")
                settings = paragraph.find(_W + "pPr")
                mark = settings.find(_W + "rPr") if settings is not None else None
                if formats and mark is not None and not len(mark):
                    mark.extend(copy.deepcopy(c) for c in formats[-1])
                    changed = True
        items[index] = (info, etree.tostring(tree, xml_declaration=True, encoding="UTF-8", standalone=True))
    if changed:
        with zipfile.ZipFile(docx, "w", zipfile.ZIP_DEFLATED) as archive:
            for info, data in items:
                archive.writestr(info, data)
