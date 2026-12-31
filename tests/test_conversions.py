"""Real conversions through the installed engines."""
import io
import time
import zipfile
from pathlib import Path

import pymupdf
import pytest

from keepsakeconvert import convert, engines, formats
from keepsakeconvert.engines import ConversionError
from keepsakeconvert.server import create_app

PUB = Path(__file__).parent / "data" / "SampleNewsletter.pub"
if not all(engines.available().values()):
    pytest.skip("the conversion engines are not installed", allow_module_level=True)


def letters(text):
    return sorted(c for c in text if c.isalpha())


@pytest.fixture(scope="module")
def newsletter(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pub")
    options = convert.Options()
    pdf = convert.convert(PUB, "pub", "pdf", folder / "pdf", options)
    return pdf, options


def test_publisher_to_pdf_is_repaired(newsletter):
    pdf, options = newsletter
    assert len(pymupdf.open(pdf)) == 4
    assert "multi-column stories rejoined" in options.notes[0]
    assert "#" not in pymupdf.open(pdf)[1].get_text()  # page numbers became real


@pytest.mark.parametrize("target", ["txt", "md", "html"])
def test_publisher_text_survives(newsletter, tmp_path, target):
    result = convert.convert(PUB, "pub", target, tmp_path, convert.Options())
    text = result.read_text(encoding="utf-8")
    for phrase in ("Living and Learning in Class X", "On Monday, we visited", "Peter Houston"):
        assert phrase in " ".join(text.split())


def test_publisher_to_word_keeps_every_letter(newsletter, tmp_path):
    word = convert.convert(PUB, "pub", "docx", tmp_path / "a", convert.Options())
    back = convert.convert(word, "docx", "txt", tmp_path / "b", convert.Options())
    from_pdf = letters("".join(p.get_text() for p in pymupdf.open(newsletter[0])))
    assert abs(len(letters(back.read_text(encoding="utf-8"))) - len(from_pdf)) < len(from_pdf) * 0.01


def test_word_table_to_text_does_not_hang(tmp_path):
    source = tmp_path / "t.md"
    source.write_text("a\n\n| x | y |\n|---|---|\n| 1 | Жук |\n", encoding="utf-8")
    word = convert.convert(source, "md", "docx", tmp_path / "a", convert.Options())
    began = time.time()
    assert "Жук" in convert.convert(word, "docx", "txt", tmp_path / "b", convert.Options()).read_text(encoding="utf-8")
    assert time.time() - began < 30


def test_damaged_files_fail_politely(tmp_path):
    for name, kind, target in (("a.pub", "pub", "pdf"), ("a.pdf", "pdf", "png"), ("a.docx", "docx", "txt"),
                               ("a.xlsx", "xlsx", "csv"), ("a.epub", "epub", "pdf"), ("a.jpg", "jpg", "png")):
        path = tmp_path / name
        path.write_bytes(PUB.read_bytes()[:3000] if kind == "pub" else b"PK\x03\x04 broken")
        with pytest.raises(ConversionError):
            convert.convert(path, kind, target, tmp_path / f"out-{kind}", convert.Options())


def test_page_choice_and_image_zip(newsletter, tmp_path):
    pdf = newsletter[0]
    few = convert.convert(pdf, "pdf", "pdf", tmp_path / "a", convert.Options(pages="2-3"))
    assert len(pymupdf.open(few)) == 2
    images = convert.convert(pdf, "pdf", "jpg", tmp_path / "b", convert.Options(dpi=50))
    assert len(zipfile.ZipFile(images).namelist()) == 4


def test_through_the_server(tmp_path):
    app = create_app(tmp_path / "work")
    client = app.test_client()
    client.environ_base["HTTP_X_KEEPSAKECONVERT"] = app.extensions["keepsakeconvert"]["key"]
    job = client.post("/api/files", data={"file": (io.BytesIO(PUB.read_bytes()), "Письмо.pub")}).get_json()
    assert (job["format"], job["suggested"][0]) == ("pub", "pdf")
    client.post(f"/api/files/{job['id']}/convert", json={"target": "pdf"})
    for _ in range(120):
        now = client.get(f"/api/files/{job['id']}").get_json()
        if now["state"] in ("done", "failed"):
            break
        time.sleep(0.5)
    assert now["state"] == "done", now
    assert now["result"]["name"] == "Письмо.pdf"
    link = client.post(f"/api/files/{job['id']}/link").get_json()["url"]
    with client.get(link) as response:
        assert response.data[:5] == b"%PDF-"
    client.delete(f"/api/files/{job['id']}")
    assert not (tmp_path / "work" / job["id"]).exists()
