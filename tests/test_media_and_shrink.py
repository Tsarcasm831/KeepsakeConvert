import io
import subprocess
import threading
import time
import zipfile

import pymupdf
import pytest
from PIL import Image

from keepsakeconvert import convert, engines, formats, media, sandbox
from keepsakeconvert.engines import ConversionError

needs_ffmpeg = pytest.mark.skipif(not engines.available()["ffmpeg"], reason="needs FFmpeg")


def photo(width=2400, height=1800) -> Image.Image:
    layers = [Image.effect_noise((width // 8, height // 8), 60).resize((width, height), Image.BICUBIC) for _ in range(3)]
    return Image.merge("RGB", layers)


def clip(path, *extra, seconds=2):
    subprocess.run([engines.find("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=25:d={seconds}",
                    *extra, str(path)], check=True)
    return path


@pytest.mark.parametrize("strong", [False, True])
def test_pdf_gets_smaller_and_keeps_its_text(tmp_path, strong):
    data = io.BytesIO()
    photo().save(data, "JPEG", quality=97)
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Hello kitten")
    page.insert_image((72, 100, 400, 350), stream=data.getvalue())
    source = tmp_path / "Album.pdf"
    document.save(source)
    made = convert.convert(source, "pdf", convert.SMALLER, tmp_path / "job", convert.Options(strong=strong))
    assert made.name == "Album (smaller).pdf" and made.stat().st_size < source.stat().st_size * 0.5
    result = pymupdf.open(made)
    assert "Hello kitten" in result[0].get_text() and len(result[0].get_images()) == 1


def test_word_file_gets_smaller_and_changes_only_its_photos(tmp_path):
    data = io.BytesIO()
    photo().save(data, "JPEG", quality=97)
    source = tmp_path / "a.docx"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w>kitten</w>")
        archive.writestr("word/media/image1.jpeg", data.getvalue())
    made = convert.convert(source, "docx", convert.SMALLER, tmp_path / "job", convert.Options())
    assert made.stat().st_size < source.stat().st_size * 0.5
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(made) as new:
        assert old.namelist() == new.namelist()
        assert old.read("word/document.xml") == new.read("word/document.xml")
        assert Image.open(io.BytesIO(new.read("word/media/image1.jpeg"))).format == "JPEG"


@pytest.mark.parametrize("kind", ["jpg", "png", "webp"])
def test_pictures_get_smaller(tmp_path, kind):
    source = tmp_path / f"a.{kind}"
    photo().save(source, **({} if kind == "png" else {"quality": 98}))
    made = convert.convert(source, kind, convert.SMALLER, tmp_path / "job", convert.Options(strong=True))
    assert formats.detect(made) == kind and made.stat().st_size < source.stat().st_size * 0.7


def test_files_that_cannot_shrink_say_so(tmp_path):
    source = tmp_path / "a.jpg"
    photo(400, 300).save(source, quality=30, optimize=True, progressive=True)
    with pytest.raises(ConversionError, match="already about as small"):
        convert.convert(source, "jpg", convert.SMALLER, tmp_path / "job", convert.Options(strong=True))


@needs_ffmpeg
def test_video_to_mp3_and_a_kind_message_without_sound(tmp_path):
    loud = clip(tmp_path / "loud.mp4", "-f", "lavfi", "-i", "sine=440:d=2", "-pix_fmt", "yuv420p")
    made = convert.convert(loud, "mp4", "mp3", tmp_path / "a", convert.Options())
    assert formats.detect(made) == "mp3"
    silent = clip(tmp_path / "silent.mp4", "-pix_fmt", "yuv420p")
    with pytest.raises(ConversionError, match="no sound"):
        convert.convert(silent, "mp4", "mp3", tmp_path / "b", convert.Options())


@needs_ffmpeg
def test_a_change_of_wrapper_keeps_the_picture_untouched(tmp_path):
    def fingerprint(path):
        return subprocess.run([engines.find("ffmpeg"), "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy", "-bsf:v",
                               "h264_mp4toannexb", "-f", "md5", "-"], capture_output=True, text=True, check=True).stdout
    source = clip(tmp_path / "a.mkv", "-pix_fmt", "yuv420p", "-c:v", "libx264")
    made = convert.convert(source, "mkv", "mp4", tmp_path / "job", convert.Options())
    assert fingerprint(source) == fingerprint(made)


@needs_ffmpeg
def test_playlists_cannot_reach_other_files(tmp_path):
    secret = clip(tmp_path / "secret.mp4", "-pix_fmt", "yuv420p")
    for number, text in enumerate((f"#EXTM3U\n#EXT-X-TARGETDURATION:9\n#EXTINF:9,\n{secret.as_uri()}\n#EXT-X-ENDLIST\n",
                                   f"ffconcat version 1.0\nfile '{secret.as_posix()}'\n")):
        trap = tmp_path / f"trap{number}.mp4"
        trap.write_text(text)
        with pytest.raises(ConversionError):
            convert.convert(trap, "mp4", "mkv", tmp_path / f"job{number}", convert.Options())


@needs_ffmpeg
def test_a_long_conversion_can_be_stopped(tmp_path):
    source = clip(tmp_path / "long.mkv", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", seconds=120)
    stop = threading.Event()
    sandbox.cancelled.set(stop)
    threading.Timer(2, stop.set).start()
    began = time.monotonic()
    try:
        with pytest.raises(ConversionError):
            convert.convert(source, "mkv", "webm", tmp_path / "job", convert.Options())
    finally:
        sandbox.cancelled.set(None)
    assert time.monotonic() - began < 8
    sandbox.remove(tmp_path / "job")
    assert not (tmp_path / "job").exists()


def test_media_is_known_by_its_content(tmp_path):
    path = tmp_path / "noname"
    for head, kind in ((b"\0\0\0\x18ftypmp42", "mp4"), (b"\0\0\0\x18ftypqt  ", "mov"), (b"\0\0\0\x18ftypheic", "heic"),
                       (b"\0\0\0\x18ftypM4A ", "m4a"), (b"RIFF\0\0\0\0WAVEfmt ", "wav"), (b"ID3\4\0", "mp3"), (b"fLaC", "flac")):
        path.write_bytes(head + bytes(400))
        assert formats.detect(path) == kind
    path.write_bytes("Hello".encode("utf-16"))  # begins with FF FE, much like an MP3
    assert formats.detect(path) not in media.AUDIO_IN


def test_songs_labelled_as_video_are_still_songs(tmp_path):
    path = tmp_path / "song.m4a"
    path.write_bytes(b"\0\0\0\x18ftypqt  " + bytes(400))
    assert formats.detect(path) == "m4a"
