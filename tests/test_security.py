import io
import zipfile

import pytest

from keepsakeconvert import convert, engines, safety
from keepsakeconvert.engines import ConversionError
from keepsakeconvert.server import create_app


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "work")


def test_nothing_private_works_without_the_key(app):
    stranger = app.test_client()
    key = app.extensions["keepsakeconvert"]["key"]
    for headers in ({}, {"X-KeepsakeConvert": "1"}, {"X-KeepsakeConvert": ""}, {"Cookie": f"key={key}"}):
        assert stranger.get("/api/info", headers=headers).status_code == 403
        assert stranger.post("/api/files", data={"file": (io.BytesIO(b"x"), "a.txt")}, headers=headers).status_code == 403
        assert stranger.post("/api/bundle", headers=headers).status_code == 403
    assert stranger.get(f"/api/info?key={key}").status_code == 403  # addresses end up in histories
    page = stranger.get("/")
    assert page.status_code == 200 and key.encode() not in page.data and "Set-Cookie" not in page.headers


def test_other_sites_and_addresses_are_refused_even_with_the_key(app):
    client = app.test_client()
    client.environ_base["HTTP_X_KEEPSAKECONVERT"] = app.extensions["keepsakeconvert"]["key"]
    assert client.get("/api/info").status_code == 200
    for headers in ({"Origin": "http://evil.example"}, {"Host": "evil.example"}, {"Sec-Fetch-Site": "same-site"}):
        assert client.get("/api/info", headers=headers).status_code == 403


def test_save_links_work_once_and_bundles_are_cleaned_up(app, caplog):
    client = app.test_client()
    client.environ_base["HTTP_X_KEEPSAKECONVERT"] = app.extensions["keepsakeconvert"]["key"]
    state = app.extensions["keepsakeconvert"]
    job = client.post("/api/files", data={"file": (io.BytesIO(b"kitten"), "private-name.txt")}).get_json()
    made = state["jobs"][job["id"]]
    made.result, made.state = made.path, "done"
    with caplog.at_level("INFO", "keepsakeconvert.activity"):
        for ask in (f"/api/files/{job['id']}/link", "/api/bundle", "/api/bundle"):
            url = client.post(ask).get_json()["url"]
            with app.test_client().get(url) as first:
                assert first.status_code == 200 and first.data
            assert app.test_client().get(url).status_code == 404
        assert len(list(state["root"].glob("all-*.zip"))) == 1
        client.delete(f"/api/files/{job['id']}")
    assert not list(state["root"].iterdir())
    assert "refused" in caplog.text and "deleted" in caplog.text
    assert "private-name" not in caplog.text and state["key"] not in caplog.text


def test_every_start_has_its_own_key(tmp_path):
    keys = {create_app(tmp_path / str(i)).extensions["keepsakeconvert"]["key"] for i in range(3)}
    assert len(keys) == 3 and all(len(k) >= 40 for k in keys)


def test_zip_bombs_are_refused(tmp_path):
    bomb = tmp_path / "b.docx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
        with archive.open("word/document.xml", "w") as part:
            for _ in range(210):
                part.write(bytes(1 << 20))
    with pytest.raises(ConversionError, match="unreasonable"):
        convert.convert(bomb, "docx", "txt", tmp_path / "out", convert.Options())


def test_page_policy_comes_first_in_the_head(tmp_path):
    for text in ("<!doctype html><html><head><title>x</title></head></html>", "<p>bare</p>"):
        page = tmp_path / "a.html"
        page.write_text(text)
        safety.lock_down_page(page)
        assert page.read_text().index("Content-Security-Policy") < 90


@pytest.mark.skipif(not engines.available()["pandoc"], reason="needs Pandoc")
@pytest.mark.parametrize("target", ["html", "epub", "docx"])
def test_scripts_do_not_survive(tmp_path, target):
    source = tmp_path / "a.md"
    source.write_text('Hello <img src=x onerror="alert(1)"> [link](javascript:alert(1)) [ok](https://example.org)\n\n'
                      "<script>alert(2)</script>\n\n<iframe src='https://example.org'></iframe>\n", encoding="utf-8")
    result = convert.convert(source, "md", target, tmp_path / "out", convert.Options())
    if target == "html":
        text = result.read_text(encoding="utf-8")
    else:
        with zipfile.ZipFile(result) as archive:
            text = "".join(archive.read(n).decode("utf-8", "replace") for n in archive.namelist())
    for bad in ("<script", "javascript:", "onerror", "<iframe"):
        assert bad not in text
    assert "Hello" in text and "https://example.org" in text
