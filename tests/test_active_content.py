"""No script or outside link may survive a conversion, whatever it is hidden in."""
import re
import zipfile

import pytest

from keepsakeconvert import convert

PAGE = """<!DOCTYPE html><html><head><title>t</title><meta http-equiv="refresh" content="0;url=http://evil.example/r">
<script>evil()</script><style>p{background:url(http://evil.example/c)}</style></head><body onload="evil()">
<p onclick="evil()">Hello kitten</p><a href="javascript:evil()">one</a> <a href="&#106;ava&#115;cript:evil()">two</a>
<a href="https://good.example/">fine</a><img src="http://evil.example/i.png"><img src="\\\\\\\\evil.example\\\\s\\\\i.png">
<iframe src="http://evil.example/f"></iframe></body></html>"""
MARKDOWN = """# Hello kitten

<script>evil()</script><meta http-equiv="refresh" content="0;url=http://evil.example/r">
<p onclick="evil()">text</p> [one](javascript:evil()) <a href="&#106;avascript:evil()">two</a> [fine](https://good.example/)
"""


def everything(path):
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            return "\n".join(archive.read(n).decode("utf-8", "replace") for n in archive.namelist()
                             if n.endswith((".html", ".xhtml", ".htm", ".opf", ".css", ".xml", ".rels", ".svg")))
    return path.read_text(encoding="utf-8", errors="replace")


@pytest.mark.parametrize("target", ["html", "epub", "docx", "odt"])
@pytest.mark.parametrize("source", ["html", "md"])
def test_nothing_active_survives(tmp_path, source, target):
    if source == target:
        pytest.skip("not a conversion")
    page = tmp_path / f"page.{source}"
    page.write_text({"html": PAGE, "md": MARKDOWN}[source], encoding="utf-8")
    made = everything(convert.convert(page, source, target, tmp_path / "job", convert.Options()))
    assert "kitten" in made
    # Text that merely mentions a script is harmless; tags, handlers and addresses are not.
    assert not re.search(r"<script|<iframe|\son\w+\s*=\s*[\"']|http-equiv=[\"']?refresh", made, re.I), made[:3000]
    assert not re.search(r"(href|src|Target)\s*=\s*[\"']?\s*(javascript|&#|\\\\|//|file:)", made, re.I)
    assert not re.search(r"(src|url\(|Target|href)[^>]{0,12}evil\.example", made)
