"""Plan and run conversions by chaining the local engines."""
from __future__ import annotations

import csv
import heapq
import io
import re
import shutil
import struct
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import engines, formats, media, pubfix, safety, sandbox, shrink, worker, wordlayout
from .engines import ConversionError


@dataclass
class Options:
    dpi: int = 200
    quality: int = 92
    pages: str = ""          # such as "1-3,7"; empty means all
    language: str = "eng"    # for reading scans
    strong: bool = False     # when making files smaller: much smaller, with visible loss
    notes: list[str] = field(default_factory=list)
    progress: Callable[[str], None] = lambda text: None


@dataclass(frozen=True)
class Step:
    source: str
    target: str
    engine: str
    cost: int
    run: Callable[[Path, Path, Options], Path]


_steps: list[Step] = []


def _add(sources, targets, engine: str, cost: int, run) -> None:
    for source in sources:
        for target in targets:
            if source != target:
                _steps.append(Step(source, target, engine, cost, run(source, target)))


# --- LibreOffice ---------------------------------------------------------------

_LO_FILTER = {
    "txt": "txt:Text (encoded):UTF8", "csv": "csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,1",
    "docx": "docx:MS Word 2007 XML", "xlsx": "xlsx:Calc MS Excel 2007 XML", "pptx": "pptx:Impress MS PowerPoint 2007 XML",
}


def _libreoffice(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        infilter = None
        if source == "csv":
            infilter = "Text - txt - csv (StarCalc):44,34,76,1"
        elif source == "tsv":
            infilter = "Text - txt - csv (StarCalc):9,34,76,1"
        elif source == "pdf":
            infilter = "impress_pdf_import"
        elif source == "html":
            infilter = "HTML (StarWriter)"
        elif source == "txt":
            infilter = "Text (encoded):UTF8" if _is_utf8(path) else None
        result = engines.libreoffice(path, _LO_FILTER.get(target, target), folder, infilter)
        if target == "docx":
            worker.call("marks", result, folder=folder)
        return result
    return run


def _is_utf8(path: Path) -> bool:
    try:
        path.read_bytes().decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


_WRITER_IN = ["docx", "doc", "docm", "dotx", "dot", "odt", "ott", "rtf", "txt", "html", "wps", "wpd",
              "pages", "hwp", "abw", "lwp"]
_CALC_IN = ["xlsx", "xls", "xlsm", "ods", "csv", "tsv", "numbers"]
_IMPRESS_IN = ["pptx", "ppt", "ppsx", "pps", "odp", "key"]
_DRAW_IN = ["odg", "vsd", "vsdx", "cdr", "wmf", "emf", "eps", "svg"]
_add(_WRITER_IN, ["pdf"], "libreoffice", 10, _libreoffice)
_add(_WRITER_IN, ["docx", "odt", "rtf", "doc"], "libreoffice", 12, _libreoffice)
_WORD_X = ["docx", "docm", "dotx"]
_add(_CALC_IN, ["pdf", "xlsx", "ods", "xls", "html"], "libreoffice", 10, _libreoffice)
_add(_IMPRESS_IN, ["pdf", "pptx", "odp", "ppt"], "libreoffice", 10, _libreoffice)
_add(_DRAW_IN, ["pdf", "odg"], "libreoffice", 10, _libreoffice)
_add(["pdf"], ["pptx", "odp"], "libreoffice", 40, _libreoffice)


def _sheets_to_text(source: str, target: str):
    """Every sheet becomes its own file, unlike a plain LibreOffice export."""
    def run(path: Path, folder: Path, options: Options) -> Path:
        from openpyxl import load_workbook
        try:
            book = load_workbook(path, read_only=True, data_only=True)
        except Exception as error:
            raise ConversionError("This spreadsheet could not be read. It may be damaged or password-protected.") from error
        made = []
        for sheet in book.worksheets:
            rows = [["" if v is None else v for v in row] for row in sheet.iter_rows(values_only=True)]
            if not rows and len(book.worksheets) > 1:
                continue
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", sheet.title).strip(" .") or "Sheet"
            out = folder / f"{path.stem} - {name}.{target}"
            with out.open("w", newline="", encoding="utf-8-sig") as handle:
                csv.writer(handle, delimiter="\t" if target == "tsv" else ",").writerows(rows)
            made.append(out)
        book.close()
        if len(made) == 1:
            return made[0].replace(folder / f"{path.stem}.{target}")
        return _bundle(made, folder / f"{path.stem}.zip")
    return run


_add(["xlsx"], ["csv", "tsv"], "builtin", 5, _sheets_to_text)


# --- Publisher -----------------------------------------------------------------

def _publisher(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        raw = engines.libreoffice(path, "odg", folder / "raw")
        fixed = folder / f"{path.stem}.odg"
        try:
            report = pubfix.Report(**worker.call("repair", raw, path, fixed, folder=folder))
        except Exception:  # an unusual file must still convert, just without repairs
            options.notes.append("Layout repairs could not be applied to this file, so check it against the original.")
            shutil.copyfile(raw, fixed)
            return fixed
        done = [(report.paragraphs_restored, "line break", "restored"),
                (report.text_boxes_wrapped, "text box", "fitted around pictures"),
                (report.pictures_rotated + report.pictures_cropped, "picture", "straightened or cropped"),
                (report.linked_stories, "multi-column story", "rejoined"),
                (report.page_numbers, "page number", "restored")]
        said = [f"{n:,} {what if n == 1 else what.replace('story', 'storie') + ('es' if what.endswith('x') else 's')} {how}"
                for n, what, how in done if n > 0]
        if said:
            options.notes.append("Repaired: " + ", ".join(said) + ".")
        return fixed
    return run


_add(["pub"], ["odg"], "libreoffice", 5, _publisher)


def _drawing_to_text(source: str, target: str):
    return lambda path, folder, options: wordlayout.odg_to_odt(path, folder / f"{path.stem}.odt")


_add(["odg"], ["odt"], "builtin", 5, _drawing_to_text)


# --- PDF -----------------------------------------------------------------------

def _open_pdf(path: Path):
    import pymupdf
    try:
        document = pymupdf.open(path)
    except Exception as error:
        raise ConversionError("This file is damaged and could not be opened.") from error
    if document.needs_pass:
        raise ConversionError("This PDF is password-protected. Remove the password first, then try again.")
    if not len(document):
        raise ConversionError("This file has no pages.")
    return document


def parse_pages(text: str, count: int) -> list[int]:
    """Turn "1-3,7" into zero-based page numbers."""
    if not text.strip():
        return list(range(count))
    pages: list[int] = []
    for part in text.replace(" ", "").split(","):
        match = re.fullmatch(r"(\d{1,6})(?:-(\d{1,6})?)?", part)
        if not match:
            raise ConversionError(f"“{part}” is not a page range. Try something like 1-3,7.")
        first = int(match[1])
        last = int(match[2]) if match[2] else (count if "-" in part else first)
        if first < 1 or last < first:
            raise ConversionError(f"“{part}” is not a page range. Try something like 1-3,7.")
        pages += range(first - 1, min(last, count))
    if not pages:
        raise ConversionError(f"Those pages are not in this document, which has {count}.")
    return list(dict.fromkeys(pages))


def _bundle(paths: list[Path], target: Path) -> Path:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in paths:
            archive.write(path, path.name)
    return target


def _pdf_images(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        from PIL import Image
        document = _open_pdf(path)
        digits = len(str(len(document)))
        made = []
        for index, page in enumerate(document, 1):
            out = folder / f"{path.stem}-{index:0{digits}}.{target}"
            if target == "svg":
                out.write_text(page.get_svg_image(text_as_path=True), encoding="utf-8")
            else:
                # Guard against poster-sized pages exhausting memory.
                dpi = min(options.dpi, int(12000 / max(page.rect.width, page.rect.height, 1) * 72))
                pixels = page.get_pixmap(dpi=max(dpi, 20), alpha=False)
                image = Image.frombytes("RGB", (pixels.width, pixels.height), pixels.samples)
                image.info["dpi"] = (dpi, dpi)
                _save_image(image, out, target, options)
            made.append(out)
        if len(made) == 1:
            return made[0].replace(folder / f"{path.stem}.{target}")
        if target == "tiff":
            frames = [Image.open(p) for p in made]
            whole = folder / f"{path.stem}.tiff"
            frames[0].save(whole, save_all=True, append_images=frames[1:], compression="tiff_lzw", dpi=(options.dpi,) * 2)
            for frame in frames:
                frame.close()
            return whole
        return _bundle(made, folder / f"{path.stem}.zip")
    return run


def _has_text(document) -> bool:
    return any(page.get_text().strip() for page in document)


def _pdf_text(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        document = _open_pdf(path)
        if not _has_text(document):
            document = _open_pdf(_read_scan(path, folder, options))
        out = folder / f"{path.stem}.txt"
        out.write_text("\n\n".join(page.get_text(sort=True).rstrip() for page in document), encoding="utf-8")
        return out
    return run


def _pdf_word(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        document = _open_pdf(path)
        if not _has_text(document):
            path = _read_scan(path, folder, options)
            document = _open_pdf(path)
        # LibreOffice lists every picture on every page, and the Word step would
        # study each of them again and again. Keep only what a page really uses.
        for page in document:
            page.clean_contents(sanitize=True)
        out = folder / f"{path.stem}.docx"
        path = folder / "slim.pdf"
        document.save(path)
        document.close()
        import logging
        from pdf2docx import Converter
        logging.getLogger().setLevel(logging.ERROR)
        converter = Converter(str(path))
        try:
            converter.convert(str(out))
        except Exception as error:
            raise ConversionError("This PDF's layout could not be turned into an editable document.") from error
        finally:
            converter.close()
        return out
    return run


def _pdf_html(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        document = _open_pdf(path)
        out = folder / f"{path.stem}.html"
        body = "\n".join(page.get_text("html") for page in document)
        out.write_text('<!doctype html><html><head><meta charset="utf-8"><style>body{background:#888}'
                       'div[id^=page]{position:relative;margin:1em auto;background:#fff}</style></head>'
                       f"<body>{body}</body></html>", encoding="utf-8")
        return out
    return run


def _pdf_markdown(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        import pymupdf4llm
        document = _open_pdf(path)
        if not _has_text(document):
            path = _read_scan(path, folder, options)
        out = folder / f"{path.stem}.md"
        out.write_text(pymupdf4llm.to_markdown(str(path), show_progress=False), encoding="utf-8")
        return out
    return run


def _pdf_tables(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        from openpyxl import Workbook
        document = _open_pdf(path)
        book = Workbook()
        book.remove(book.active)
        clean = lambda v: re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", v or "")
        for number, page in enumerate(document, 1):
            for index, table in enumerate(page.find_tables().tables, 1):
                sheet = book.create_sheet(f"Page {number} table {index}")
                for row in table.extract():
                    sheet.append([_number(clean(cell)) for cell in row])
        if not book.worksheets:
            sheet = book.create_sheet("Text")
            for page in document:
                for line in page.get_text(sort=True).splitlines():
                    if line.strip():
                        sheet.append([_safe_cell(c) for c in re.split(r"\s{2,}|\t", clean(line.strip()))])
            options.notes.append("No tables were found, so the text was placed in rows.")
        out = folder / f"{path.stem}.xlsx"
        book.save(out)
        return out
    return run


def _safe_cell(text: str) -> str:
    # Text from a document must never turn into a live formula.
    return "'" + text if text[:1] == "=" else text


def _number(text: str):
    text = text.strip()
    if re.fullmatch(r"-?(0|[1-9]\d{0,14})(\.\d+)?", text):
        return float(text) if "." in text else int(text)
    return _safe_cell(text)


def _read_scan(path: Path, folder: Path, options: Options) -> Path:
    """Use Tesseract to add a text layer to a scanned PDF."""
    import pymupdf
    scans = folder / "scan"
    scans.mkdir(exist_ok=True)
    whole = pymupdf.open()
    for index, page in enumerate(_open_pdf(path)):
        image = scans / f"{index}.png"
        page.get_pixmap(dpi=300, alpha=False).save(image)
        whole.insert_pdf(pymupdf.open(_tesseract(image, scans / str(index), "pdf", options)))
        image.unlink()
    out = scans / f"{path.stem}.pdf"
    whole.save(out, garbage=3, deflate=True)
    options.notes.append("This was a scan, so its text was recognized automatically. Check it for mistakes.")
    return out


def _tesseract(image: Path, base: Path, kind: str, options: Options) -> Path:
    language = options.language if options.language in languages() else "eng"
    result = engines.run("tesseract", [str(image), str(base), "-l", language, kind], cwd=image.parent)
    out = base.with_name(f"{base.name}.{kind}")
    if result.returncode or not out.is_file():
        raise ConversionError("The text in this image could not be recognized.")
    return out


@lru_cache(maxsize=1)
def languages() -> tuple[str, ...]:
    return engines.tesseract_languages()


_PIXELS = ["jpg", "png", "webp", "gif", "bmp", "tiff", "avif"]
_add(["pdf", "xps"], [*_PIXELS, "svg"], "builtin", 20, _pdf_images)
_add(["pdf", "xps"], ["txt"], "builtin", 20, _pdf_text)
_add(["pdf"], ["docx"], "builtin", 30, _pdf_word)
_add(["pdf"], ["html"], "builtin", 30, _pdf_html)
_add(["pdf"], ["md"], "builtin", 30, _pdf_markdown)
_add(["pdf"], ["xlsx"], "builtin", 40, _pdf_tables)


def _to_pdf(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        out = folder / f"{path.stem}.pdf"
        out.write_bytes(_open_pdf(path).convert_to_pdf())
        return out
    return run


_add(["xps", "cbz"], ["pdf"], "builtin", 8, _to_pdf)


# --- images --------------------------------------------------------------------

def _save_image(image, out: Path, target: str, options: Options) -> None:
    from PIL import Image
    extra = {k: image.info[k] for k in ("icc_profile", "dpi") if image.info.get(k)}
    if target in ("jpg", "bmp", "pdf") and image.mode not in ("RGB", "L"):
        if "A" in image.mode or "transparency" in image.info:
            image = image.convert("RGBA")
            white = Image.new("RGB", image.size, "white")
            white.paste(image, mask=image.getchannel("A"))
            image = white
        else:
            image = image.convert("RGB")
            extra.pop("icc_profile", None)  # it described the old colour mode
    elif target in ("webp", "avif", "png") and image.mode not in ("RGB", "RGBA", "L", "P", "I;16"):
        image = image.convert("RGBA" if "A" in image.mode else "RGB")
    if target == "jpg":
        image.save(out, "JPEG", quality=options.quality, optimize=True, subsampling=0 if options.quality >= 90 else 2, **extra)
    elif target in ("webp", "avif"):
        extra.pop("dpi", None)
        # Icons and drawings with few colours smear when compressed like photos, and gain nothing from it.
        crisp = image.width * image.height <= 65_536 or image.mode in ("1", "P") or image.getcolors(256) is not None
        if target == "webp":
            image.save(out, "WEBP", lossless=crisp, quality=100 if crisp else options.quality, **extra)
        else:
            fine = crisp or options.quality >= 90
            image.save(out, "AVIF", quality=100 if crisp else options.quality, subsampling="4:4:4" if fine else "4:2:0", **extra)
    elif target == "tiff":
        image.save(out, "TIFF", compression="tiff_lzw", **extra)
    elif target == "ico":
        image = image.convert("RGBA")
        side = max(image.size)
        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
        square.save(out, "ICO", sizes=[(s, s) for s in (16, 32, 48, 64, 128, 256) if s <= max(side, 16)])
    else:
        image.save(out, {"png": "PNG", "gif": "GIF", "bmp": "BMP"}[target])


def _deep_psd(path: Path):
    """Read the finished picture of a 16-bit Photoshop file, which Pillow cannot. Returns None for other files."""
    from PIL import Image, ImageOps
    with path.open("rb") as file:
        head = file.read(26)
        if len(head) < 26 or head[:6] != b"8BPS\0\1":
            return None
        channels, height, width, depth, mode = struct.unpack(">HIIHH", head[12:])
        kind, colours = {1: ("L", 1), 3: ("RGB", 3), 4: ("CMYK", 4)}.get(mode, ("", 0))
        if depth != 16 or not kind or channels < colours or not width or not height:
            return None
        if width * height > 2 * Image.MAX_IMAGE_PIXELS:
            raise Image.DecompressionBombError
        for _ in range(3):  # colour table, resources, layers
            file.seek(struct.unpack(">I", file.read(4))[0], 1)
        packing = struct.unpack(">H", file.read(2))[0]
        planes = []
        if packing == 0:
            for _ in range(colours):
                data = file.read(width * height * 2)
                planes.append(Image.frombytes("L", (width, height), data[::2]))  # the upper half of each value
        elif packing == 1:
            sizes = struct.unpack(f">{channels * height}H", file.read(channels * height * 2))
            for plane in range(colours):
                rows = bytearray()
                for size in sizes[plane * height:(plane + 1) * height]:
                    rows += _unpack_bits(file.read(size), width * 2)[::2]
                planes.append(Image.frombytes("L", (width, height), bytes(rows)))
        else:
            return None
    image = planes[0] if kind == "L" else Image.merge(kind, planes)
    return ImageOps.invert(image) if kind == "CMYK" else image  # Photoshop stores ink upside down


def _unpack_bits(data: bytes, length: int) -> bytes:
    out, at = bytearray(), 0
    while at < len(data) and len(out) < length:
        code = data[at]
        if code < 128:
            out += data[at + 1:at + 2 + code]
            at += 2 + code
        else:
            if code > 128:
                out += data[at + 1:at + 2] * (257 - code)
            at += 2 if code > 128 else 1
    return bytes(out[:length].ljust(length, b"\0"))


def _open_image(path: Path):
    import pillow_heif
    from PIL import Image
    pillow_heif.register_heif_opener()
    try:
        image = _deep_psd(path) or Image.open(path)
        image.load()
    except Image.DecompressionBombError as error:
        raise ConversionError("This image is too large to convert safely.") from error
    except Exception as error:
        raise ConversionError("This image is damaged or of an unsupported kind.") from error
    return image


def _image(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        from PIL import ImageOps, ImageSequence
        image = _open_image(path)
        out = folder / f"{path.stem}.{target}"
        count = getattr(image, "n_frames", 1) if source in ("gif", "tiff", "webp", "png") else 1
        if count > 1 and target in ("gif", "webp"):
            frames = [f.copy() for f in ImageSequence.Iterator(image)]
            frames[0].save(out, save_all=True, append_images=frames[1:], loop=image.info.get("loop", 0),
                           duration=image.info.get("duration", 100))
            return out
        if count > 1 and source == "tiff":
            if target == "pdf":
                return _images_to_pdf([ImageOps.exif_transpose(f.copy()) for f in ImageSequence.Iterator(image)], out, options)
            made = []
            for i, frame in enumerate(ImageSequence.Iterator(image), 1):
                made.append(folder / f"{path.stem}-{i}.{target}")
                _save_image(frame.copy(), made[-1], target, options)
            return _bundle(made, folder / f"{path.stem}.zip")
        image = ImageOps.exif_transpose(image)
        if target == "pdf":
            return _images_to_pdf([image], out, options)
        _save_image(image, out, target, options)
        return out
    return run


def _images_to_pdf(images, out: Path, options: Options) -> Path:
    import pymupdf
    document = pymupdf.open()
    for image in images:
        buffer = io.BytesIO()
        lossless = image.mode in ("1", "L", "P") or image.format == "PNG"
        flat = image.convert("RGB") if "A" not in image.mode and "transparency" not in image.info else image.convert("RGBA")
        if flat.mode == "RGBA":
            from PIL import Image
            white = Image.new("RGB", flat.size, "white")
            white.paste(flat, mask=flat.getchannel("A"))
            flat = white
        flat.save(buffer, "PNG" if lossless else "JPEG", **({} if lossless else {"quality": 95}))
        dpi = image.info.get("dpi", (0, 0))[0]
        dpi = float(dpi) if 50 <= float(dpi or 0) <= 1200 else 150
        page = document.new_page(width=flat.width * 72 / dpi, height=flat.height * 72 / dpi)
        page.insert_image(page.rect, stream=buffer.getvalue())
    document.save(out, garbage=3, deflate=True)
    return out


def _image_text(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        from PIL import ImageOps
        clean = folder / "scan.png"
        ImageOps.exif_transpose(_open_image(path)).convert("RGB").save(clean, dpi=(300, 300))
        options.notes.append("The text was recognized from a picture. Check it for mistakes.")
        return _tesseract(clean, folder / path.stem, "txt", options)
    return run


_IMAGE_IN = [*_PIXELS, "heic", "ico", "psd", "tga"]
_add(_IMAGE_IN, [*_PIXELS, "ico", "pdf"], "builtin", 5, _image)
_add(_IMAGE_IN, ["txt"], "tesseract", 25, _image_text)


# --- e-books and markup --------------------------------------------------------

def _calibre(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        out = folder / f"{path.stem}.{target}"
        extra = ["--pdf-page-numbers", "--paper-size", "a5"] if target == "pdf" else []
        if target == "epub":
            extra = ["--no-default-epub-cover", "--no-svg-cover"]
        result = engines.run("calibre", [str(path), str(out), *extra], cwd=folder)
        if not out.is_file() or not out.stat().st_size:
            if "DRM" in result.stdout + result.stderr:
                raise ConversionError("This e-book is copy-protected (DRM), so it cannot be converted.")
            raise ConversionError("This e-book could not be converted. It may be damaged.")
        return out
    return run


_EBOOK_IN = ["epub", "mobi", "azw3", "azw", "fb2", "lit", "pdb"]
_EBOOK_OUT = ["epub", "mobi", "azw3", "fb2"]
_add(_EBOOK_IN, [*_EBOOK_OUT, "pdf", "docx", "txt", "rtf"], "calibre", 15, _calibre)
_add(["docx", "odt", "html", "txt", "rtf"], _EBOOK_OUT, "calibre", 20, _calibre)
_add(["pdf"], _EBOOK_OUT, "calibre", 45, _calibre)

_PANDOC = {"md": "markdown", "rst": "rst", "tex": "latex", "org": "org", "ipynb": "ipynb", "docx": "docx",
           "docm": "docx", "dotx": "docx", "odt": "odt", "html": "html", "epub": "epub"}


def _has_text_boxes(path: Path) -> bool:
    if not zipfile.is_zipfile(path):
        return False
    with zipfile.ZipFile(path) as archive:
        return any(word in archive.read(name) for name, word in (("word/document.xml", b"txbxContent"), ("content.xml", b"<draw:text-box"))
                   if name in archive.namelist())


def _holds_pictures(path: Path) -> bool:
    if not zipfile.is_zipfile(path):
        return False
    with zipfile.ZipFile(path) as archive:
        return any(re.search(r"(?i)(media|pictures|images?)/.+\.(jpe?g|png|gif|emf|wmf|webp)$", n) for n in archive.namelist())


def _pandoc(source: str, target: str):
    def run(path: Path, folder: Path, options: Options) -> Path:
        out = folder / f"{path.stem}.{target}"
        reader = _PANDOC[source]
        if source in (*_WORD_X, "odt") and _has_text_boxes(path):
            # Pandoc skips text boxes without a word; Calibre reads them.
            plain = folder / f"{path.stem}.{reader}"
            if plain != path:
                shutil.copyfile(path, plain)
            path, reader = _calibre(reader, "epub")(plain, folder, options), "epub"
        if _holds_pictures(path) and target in ("md", "rst", "tex", "org"):
            options.notes.append("This format holds text only, so pictures were left out.")
        if target not in ("html", "epub", "docx", "odt") and reader in ("epub", "html"):
            reader += "-native_divs-native_spans"  # layout wrappers are only clutter in text
        writer = {"md": "gfm-raw_html", "html": "html5", "txt": "plain"}.get(target, _PANDOC.get(target, target))
        # --sandbox: the document may not read other files or fetch anything.
        args = ["--sandbox", "-f", reader, "-t", writer, "--wrap=none", "-o", str(out), str(path),
                f"--lua-filter={Path(__file__).with_name('no-scripts.lua')}"]
        if target in ("html", "tex"):
            args += ["--standalone", "--metadata", f"pagetitle={path.stem}"]
        if target == "html":
            args.append("--embed-resources")
        elif target in ("md", "rst", "tex", "org", "txt"):
            args.append(f"--lua-filter={Path(__file__).with_name('text-only.lua')}")
        result = engines.run("pandoc", args, cwd=folder)
        if result.returncode or not out.is_file():
            raise ConversionError("This document could not be read. Check that it is what its name says.")
        return out
    return run


_MARKUP = ["md", "rst", "tex", "org", "ipynb"]
_add(_MARKUP, ["docx", "odt", "html", "epub", "md", "rst", "tex", "org", "txt"], "pandoc", 10, _pandoc)
_add(["docx", "odt", "html", "epub"], ["md", "rst", "tex", "org"], "pandoc", 14, _pandoc)
_add(["epub"], ["html"], "pandoc", 14, _pandoc)
_add([*_WORD_X, "odt", "html"], ["txt"], "pandoc", 14, _pandoc)
_add([*_WORD_X, "odt"], ["html"], "pandoc", 14, _pandoc)


# --- planning ------------------------------------------------------------------

@lru_cache(maxsize=1)
def _graph() -> dict[str, list[Step]]:
    ready = {**engines.available(), "builtin": True}
    graph: dict[str, list[Step]] = {}
    for step in _steps:
        if ready[step.engine]:
            graph.setdefault(step.source, []).append(step)
    return graph


# Steps that turn structure into pictures or loose text cannot lead anywhere good.
_DEAD_ENDS = {"jpg", "png", "webp", "gif", "bmp", "tiff", "avif", "ico", "txt", "svg", "csv", "tsv"}


# --- video and audio -----------------------------------------------------------

_add(media.VIDEO_IN, [*media.VIDEO_OUT, *media.AUDIO_OUT, "gif"], "ffmpeg", 10, media.convert)
_add(media.AUDIO_IN, media.AUDIO_OUT, "ffmpeg", 10, media.convert)
_add(["gif"], ["mp4", "webm", "mov"], "ffmpeg", 10, media.convert)
_MEDIA = {*media.VIDEO_IN, *media.VIDEO_OUT, *media.AUDIO_IN}


# --- the same kind of file, but smaller ----------------------------------------

SMALLER = "smaller"  # stands in for a target format


def _shrinker(kind: str) -> Step | None:
    if kind in shrink.KINDS:
        return Step(kind, kind, "builtin", 0, shrink.run(kind))
    if kind in media.SHRINKS and engines.find("ffmpeg"):
        return Step(kind, kind, "ffmpeg", 0, media.shrink(kind))
    return None


def can_shrink(kind: str) -> bool:
    return _shrinker(kind) is not None


@lru_cache(maxsize=None)
def routes(source: str) -> dict[str, tuple[Step, ...]]:
    """The best chain of steps from a format to every format it can become."""
    best: dict[str, tuple[int, tuple[Step, ...]]] = {source: (0, ())}
    queue: list = [(0, 0, source, ())]
    ticket = 0
    while queue:
        cost, _, here, path = heapq.heappop(queue)
        if cost > best[here][0] or len(path) >= 4 or (path and here in _DEAD_ENDS):
            continue
        for step in _graph().get(here, []):
            if path and (source in _MEDIA or step.target in _MEDIA):
                continue  # sound and video convert in one go or not at all
            total = cost + step.cost + (3 if path else 0)
            if step.target != source and total < best.get(step.target, (10 ** 9,))[0]:
                best[step.target] = (total, (*path, step))
                ticket += 1
                heapq.heappush(queue, (total, ticket, step.target, (*path, step)))
    best.pop(source)
    return {target: path for target, (_, path) in best.items()}


_SUGGESTED = {
    "Publisher": ["pdf", "docx", "pptx", "png"], "Document": ["pdf", "docx", "odt", "txt"],
    "Spreadsheet": ["xlsx", "pdf", "csv", "ods"], "Presentation": ["pdf", "pptx", "odp", "png"],
    "E-book": ["epub", "pdf", "azw3", "docx"], "Image": ["jpg", "png", "pdf", "webp"],
    "Drawing": ["pdf", "png", "svg", "jpg"], "Video": ["mp4", "mp3", "mov", "gif"], "Audio": ["mp3", "wav", "m4a", "flac"],
}
_FIRST = {"pdf": ["docx", "jpg", "png", "txt"], "heic": ["jpg", "png", "pdf", "webp"]}


def suggestions(source: str) -> dict:
    possible = routes(source)
    group = formats.FORMATS[source].group
    favourites = [t for t in _FIRST.get(source, _SUGGESTED[group]) if t in possible]
    groups: dict[str, list[str]] = {}
    for ext, known in formats.FORMATS.items():
        if ext in possible:
            groups.setdefault(known.group, []).append(ext)
    if source == "pdf":
        groups.setdefault("Document", []).insert(0, "pdf")  # to keep only some pages
    return {"suggested": favourites, "groups": groups, "canShrink": can_shrink(source)}


def _select_pages(path: Path, folder: Path, options: Options) -> Path:
    document = _open_pdf(path)
    chosen = parse_pages(options.pages, len(document))
    if chosen == list(range(len(document))):
        return path
    document.select(chosen)
    out = folder / path.name
    document.save(out, garbage=3, deflate=True)
    return out


def builtin(source: str, target: str):
    """The function behind a step that is done by our own Python code."""
    if source == target:
        return shrink.run(source)
    return next(s.run for s in _steps if (s.source, s.target) == (source, target) and s.engine in _OWN)


_OWN = ("builtin", "tesseract")  # these read files with Python libraries, so worker.py runs them


def _inside(made: str, folder: Path) -> Path:
    """Accept a result only if it is a plain file in the working folder, not a link to elsewhere."""
    path = Path(made)
    if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
        raise ConversionError("The conversion produced an unexpected result, so it was stopped.")
    return path


def convert(path: Path, source: str, target: str, folder: Path, options: Options,
            progress: Callable[[str], None] = lambda text: None) -> Path:
    """Convert a file, returning the result inside folder."""
    smaller, options.progress = target == SMALLER, progress
    if source == target == "pdf":
        steps: tuple[Step, ...] = ()
    elif target == SMALLER and can_shrink(source):
        steps, target = (_shrinker(source),), source
    elif target in routes(source):
        steps = routes(source)[target]
    else:
        raise ConversionError(f"Converting {source.upper()} to {target.upper()} is not supported.")
    safety.check_archive(path)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        sandbox.share(folder)
    except OSError as error:
        raise ConversionError("The protected area for conversions could not be set up, so nothing was opened.") from error
    settings = {"dpi": options.dpi, "quality": options.quality, "pages": options.pages, "language": options.language, "strong": options.strong}
    (folder / "source").mkdir(exist_ok=True)
    current, trimmed = Path(shutil.copyfile(path, folder / "source" / path.name)), False
    for number in range(len(steps) + 1):
        kind = steps[number].source if number < len(steps) else target
        if options.pages.strip() and kind == "pdf" and not trimmed:
            work = folder / f"pages{number}"
            work.mkdir(exist_ok=True)
            current = _inside(worker.call("pages", current, work, settings, folder=folder)["path"], folder)
            trimmed = True
        if number == len(steps):
            break
        step = steps[number]
        progress("Making it smaller" if smaller else f"Making {step.target.upper()}" + (f" (step {number + 1} of {len(steps)})" if len(steps) > 1 else ""))
        work = folder / f"step{number}"
        work.mkdir(exist_ok=True)
        if step.source in safety.KINDS:
            current = _inside(worker.call("disarm", current, step.source, work / "clean", folder=folder)["path"], folder)
        if step.engine in _OWN:
            reply = worker.call("step", step.source, step.target, current, work, settings, folder=folder)
            options.notes += [str(n) for n in reply["notes"]]
            made = reply["path"]
        else:
            made = step.run(current, work, options)
        current = _inside(str(made), folder)
        if step.target in safety.SHOWN:  # clean what came out as well: Markdown, for one, can carry a script through
            current = _inside(worker.call("disarm", current, step.target, work / "safe", folder=folder)["path"], folder)
        if current.suffix == ".zip" and number < len(steps) - 1:
            raise ConversionError("This conversion would mix up several pages, so it was stopped.")
    if options.pages.strip() and not trimmed:
        options.notes.append("The page range only applies when a PDF is involved, so everything was converted.")
    if not current.is_file() or current.stat().st_size == 0:
        if target in ("txt", "md", "html", "rst", "org", "tex", "csv", "tsv"):
            raise ConversionError("No readable text was found in this file.")
        raise ConversionError("The conversion produced an empty file.")
    if smaller:
        if current.stat().st_size >= path.stat().st_size * 0.97:
            raise ConversionError("This file is already about as small as it can get" + (
                "." if options.strong else ' at this setting. Try "Much smaller" in Settings.'))
        current = current.replace(current.with_name(f"{path.stem} (smaller){current.suffix}"))
    if target == "html" and steps:
        safety.lock_down_page(current)
    return current
