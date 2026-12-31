"""Make documents and pictures smaller without changing what kind of file they are.

Nearly all the weight of a large document is in its photos, so those are saved
again at a sensible size. Text, fonts and layout are never touched.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

PICTURES = ["jpg", "png", "webp", "avif", "tiff"]
PACKAGES = ["docx", "docm", "dotx", "xlsx", "xlsm", "pptx", "ppsx", "odt", "ods", "odp", "odg", "epub"]
KINDS = ["pdf", *PICTURES, *PACKAGES]

_QUALITY = (78, 55)       # normal, strong
_LONGEST = (2200, 1280)   # pixels, for photos inside documents
_DPI = (150, 100)


def run(kind: str):
    if kind == "pdf":
        return _pdf
    return _package if kind in PACKAGES else _picture


def _pdf(path: Path, folder: Path, options) -> Path:
    from .convert import _open_pdf
    document = _open_pdf(path)
    # How large each photo is really shown, in inches. Asking PyMuPDF which photo
    # is where takes minutes for a long book, so they are matched by their size in
    # pixels; of two alike, the larger one counts. Its own rewriting leaves the old
    # photos in the file next to the new ones, so that is no help either.
    shown: dict[tuple[int, int], float] = {}
    photos: set[int] = set()
    for page in document:
        photos.update(image[0] for image in page.get_images(full=True))
        for place in page.get_image_info():
            a, b, c, d, *_ = place["transform"]
            inches = max((a * a + b * b) ** 0.5, (c * c + d * d) ** 0.5) / 72
            size = place["width"], place["height"]
            shown[size] = max(shown.get(size, 0), inches)
    for xref in photos:
        try:
            _pdf_photo(document, xref, shown, options.strong)
        except (OSError, ValueError, RuntimeError):
            continue  # leave a picture we cannot read as it is
    out = folder / path.name
    document.save(out, garbage=4, deflate=True, deflate_fonts=True, use_objstms=1)
    return out


def _pdf_photo(document, xref: int, shown: dict, strong: bool) -> None:
    import pymupdf
    from PIL import Image

    def key(name: str) -> str:
        return document.xref_get_key(xref, name)[1]

    raw = document.xref_stream_raw(xref)
    if len(raw) < 10_000 or key("ImageMask") == "true" or key("Mask") != "null" or key("Decode") != "null":
        return
    jpeg = key("Filter").strip("[] ") == "/DCTDecode"
    if jpeg:
        image = Image.open(io.BytesIO(raw))
        if image.mode not in ("RGB", "L"):  # print colours: best left alone
            return
    else:
        pixels = pymupdf.Pixmap(document, xref)
        if pixels.colorspace is None or pixels.colorspace.n not in (1, 3) or pixels.alpha:
            return
        image = Image.frombytes("L" if pixels.colorspace.n == 1 else "RGB", (pixels.width, pixels.height), pixels.samples)
        if image.getcolors(4096) is not None:  # a drawing or screenshot, which JPEG would smear
            return
    limit = round(shown.get(image.size, 0) * _DPI[strong])
    if limit and max(image.size) > limit * 1.2:
        image.thumbnail((limit, limit), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=_QUALITY[strong], optimize=True, progressive=True)
    if buffer.tell() > len(raw) * 0.95:
        return
    document.update_stream(xref, buffer.getvalue(), compress=False)
    document.xref_set_key(xref, "Filter", "/DCTDecode")
    document.xref_set_key(xref, "DecodeParms", "null")
    document.xref_set_key(xref, "Width", str(image.width))
    document.xref_set_key(xref, "Height", str(image.height))
    document.xref_set_key(xref, "BitsPerComponent", "8")
    if not jpeg:
        document.xref_set_key(xref, "ColorSpace", "/DeviceGray" if image.mode == "L" else "/DeviceRGB")


def _picture(path: Path, folder: Path, options) -> Path:
    from PIL import ImageOps

    from .convert import _open_image
    image = _open_image(path)
    out = folder / path.name
    kind = path.suffix[1:].lower()
    if getattr(image, "n_frames", 1) > 1:
        from .engines import ConversionError
        raise ConversionError("Pictures with several frames or pages can't be made smaller here.")
    keep = {"icc_profile": image.info["icc_profile"]} if image.info.get("icc_profile") else {}
    image = ImageOps.exif_transpose(image)
    if options.strong and kind != "png":
        image.thumbnail((2560, 2560))
    out.write_bytes(_squeeze(image, kind, options.strong, keep))
    return out


def _squeeze(image, kind: str, strong: bool, keep: dict) -> bytes:
    from PIL import Image
    buffer, quality = io.BytesIO(), _QUALITY[strong]
    if kind == "jpg":
        if image.mode not in ("RGB", "L", "CMYK"):
            image = image.convert("RGB")
        image.save(buffer, "JPEG", quality=quality, optimize=True, progressive=True, **keep)
    elif kind == "png":
        if strong and image.mode not in ("P", "1", "L") and image.getcolors(256) is None:
            solid = image.convert("RGBA")
            solid = solid.convert("RGB") if solid.getchannel("A").getextrema()[0] == 255 else solid
            method = Image.Quantize.MEDIANCUT if solid.mode == "RGB" else Image.Quantize.FASTOCTREE
            image = solid.quantize(256, method=method)
        image.save(buffer, "PNG", optimize=True, **keep)
    elif kind == "tiff":
        image.save(buffer, "TIFF", compression="tiff_adobe_deflate", **keep)
    else:
        if image.mode not in ("RGB", "RGBA", "L"):
            image = image.convert("RGBA" if "A" in image.mode or "transparency" in image.info else "RGB")
        image.save(buffer, kind.upper(), quality=quality, **({"method": 6} if kind == "webp" else {}), **keep)
    return buffer.getvalue()


def _package(path: Path, folder: Path, options) -> Path:
    from PIL import Image, ImageOps
    out = folder / path.name
    with zipfile.ZipFile(path) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as new:
        for item in old.infolist():
            data = old.read(item)
            kind = {"jpg": "jpg", "jpeg": "jpg", "png": "png"}.get(item.filename.rpartition(".")[2].lower())
            if kind and len(data) > 20_000:
                try:
                    with Image.open(io.BytesIO(data)) as image:
                        if image.format == ("JPEG" if kind == "jpg" else "PNG"):
                            keep = {"icc_profile": image.info["icc_profile"]} if image.info.get("icc_profile") else {}
                            photo = ImageOps.exif_transpose(image)
                            photo.thumbnail((_LONGEST[options.strong],) * 2)
                            smaller = _squeeze(photo, kind, options.strong, keep)
                            data = smaller if len(smaller) < len(data) else data
                except (OSError, ValueError, Image.DecompressionBombError):
                    pass  # leave a picture we cannot read as it is
            # E-books and OpenDocument files must begin with their type, unpacked.
            new.writestr(item.filename, data, zipfile.ZIP_STORED if item.filename == "mimetype" else zipfile.ZIP_DEFLATED)
    return out
