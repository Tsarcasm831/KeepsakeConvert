import io
import zipfile

import pytest

from keepsakeconvert import convert, formats
from keepsakeconvert.engines import ConversionError
from keepsakeconvert.server import clean_name, create_app


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "work")


@pytest.fixture
def client(app):
    client = app.test_client()
    client.environ_base["HTTP_X_KEEPSAKECONVERT"] = app.extensions["keepsakeconvert"]["key"]
    return client




def send(client, name, data, headers=None):
    return client.post("/api/files", data={"file": (io.BytesIO(data), name)}, headers=headers)


@pytest.mark.parametrize("name, data, expected", [
    ("a.txt", b"%PDF-1.7 ...", "pdf"),            # content beats the name
    ("photo.png", b"\xff\xd8\xff\xe0....", "jpg"),
    ("a.md", b"# Title", "md"),
    ("noname", b"<!DOCTYPE html><html>", "html"),
    ("noname", b"just words", "txt"),
    ("a.csv", b"a,b", "csv"),
    ("a.xyz", b"\x00\x01\x02", None),
    ("a.txt", b"\x00\x01\x02", None),
    ("empty.docx", b"", None),
])
def test_detect(tmp_path, name, data, expected):
    path = tmp_path / name
    path.write_bytes(data)
    assert formats.detect(path) == expected


def test_detect_zip_kinds(tmp_path):
    for inside, expected in (("word/document.xml", "docx"), ("xl/workbook.xml", "xlsx"), ("ppt/presentation.xml", "pptx")):
        path = tmp_path / "file.bin"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(inside, "x")
        assert formats.detect(path) == expected


def test_page_ranges():
    assert convert.parse_pages("", 3) == [0, 1, 2]
    assert convert.parse_pages("1-2, 2,4-", 5) == [0, 1, 3, 4]
    for bad in ("0", "3-1", "x", "9"):
        with pytest.raises(ConversionError):
            convert.parse_pages(bad, 5)


def test_every_format_has_routes_and_suggestions():
    for ext in formats.FORMATS:
        assert convert.routes(ext), ext
        offer = convert.suggestions(ext)
        assert offer["suggested"], ext
        assert ext not in offer["suggested"]


def test_publisher_never_goes_through_a_pdf_to_reach_word():
    assert [s.target for s in convert.routes("pub")["docx"]] == ["odg", "odt", "docx"]


@pytest.mark.parametrize("name, expected", [
    ("../../evil.pdf", "evil.pdf"), ("C:\\x\\письмо.pub", "письмо.pub"), ("con.txt", "_con.txt"),
    ('a<b>:"|?*.txt', "a_b______.txt"), ("...", "document"),
])
def test_clean_name(name, expected):
    assert clean_name(name) == expected


def test_other_sites_are_refused(client):
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert send(client, "a.txt", b"hello", headers={"X-KeepsakeConvert": "wrong"}).status_code == 403
    assert client.get("/").status_code == 200
    assert "default-src 'none'" in client.get("/").headers["Content-Security-Policy"]


def test_unknown_and_empty_files_are_refused(client, tmp_path):
    assert send(client, "a.xyz", b"\x00\x01").status_code == 415
    assert "empty" in send(client, "a.txt", b"").get_json()["error"]
    assert not list((tmp_path / "work").iterdir())  # nothing is left behind


def test_bad_requests(client):
    job = send(client, "a.txt", b"hello").get_json()
    url = f"/api/files/{job['id']}/convert"
    assert client.post(url, json={"target": "exe"}).status_code == 400
    assert client.post(url, json={"target": "pdf", "dpi": "x"}).status_code == 400
    assert client.get("/api/files/nope").status_code == 404
    assert client.post(f"/api/files/{job['id']}/link").status_code == 404


def test_formulas_from_documents_stay_text():
    assert convert._number("=cmd()") == "'=cmd()"
    assert convert._number("12.5") == 12.5
    assert convert._number("007") == "007"


def test_program_debug_files_are_not_ebooks(tmp_path):
    path = tmp_path / "app.pdb"
    path.write_bytes(b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\0\0\0" + bytes(100))
    assert formats.detect(path) is None
    path.write_bytes(b"Book".ljust(60, b"\0") + b"TEXtREAd" + bytes(100))
    assert formats.detect(path) == "mobi"


@pytest.mark.parametrize("packed", [False, True])
def test_deep_photoshop_files_can_be_read(tmp_path, packed):
    import struct
    size, colours = (4, 3), (200, 100, 50)
    rows = [struct.pack(">H", c * 257) * size[0] for c in colours for _ in range(size[1])]
    body = b"\0\0" + b"".join(rows)
    if packed:
        squeezed = [bytes([256 + 1 - len(r), r[0]]) for r in rows]
        body = b"\0\1" + b"".join(struct.pack(">H", len(r)) for r in squeezed) + b"".join(squeezed)
    path = tmp_path / "a.psd"
    path.write_bytes(b"8BPS\0\1" + bytes(6) + struct.pack(">HIIHH", 3, size[1], size[0], 16, 3) + bytes(12) + body)
    image = convert._open_image(path)
    assert image.size == size and set(image.getdata()) == {colours}


def test_a_batch_is_listed_in_one_go(client):
    ids = {send(client, f"note {n}.txt", b"hello").get_json()["id"] for n in range(30)}
    listed = client.get("/api/files").get_json()["files"]
    assert {f["id"] for f in listed} == ids and all(f["state"] == "ready" for f in listed)
