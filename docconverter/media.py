"""Video and audio, by FFmpeg.

Sound and pictures are copied untouched whenever the new format allows it, and
only encoded again when it does not.
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from . import engines
from .engines import ConversionError

VIDEO_IN = ["mp4", "m4v", "mov", "mkv", "webm", "avi", "wmv", "flv", "mpg", "ts", "3gp", "ogv"]
VIDEO_OUT = ["mp4", "mov", "mkv", "webm", "avi", "wmv", "mpg"]
AUDIO_IN = ["mp3", "wav", "m4a", "aac", "flac", "ogg", "opus", "wma", "aiff", "amr"]
AUDIO_OUT = ["mp3", "wav", "m4a", "aac", "flac", "ogg", "opus", "wma", "aiff"]
SHRINKS = ["mp4", "m4v", "mov", "mkv", "webm", "mp3", "m4a", "aac", "ogg", "opus", "wma"]

HOURS = 6 * 3600
_slot = threading.BoundedSemaphore(2)  # each one already uses every processor core

# Only files, never addresses, whatever a playlist hidden in the file asks for.
_CAREFUL = ["-hide_banner", "-nostdin", "-y", "-protocol_whitelist", "file,pipe"]
_MUXER = {"mkv": "matroska", "m4a": "ipod", "aac": "adts", "wma": "asf", "wmv": "asf", "mpg": "mpeg", "m4v": "mp4"}
_TEXT_SUBTITLES = {"subrip", "ass", "ssa", "mov_text", "webvtt", "text"}


def look(path: Path) -> dict:
    """What is in the file: its streams and length."""
    done = engines.run("ffprobe", ["-v", "error", "-protocol_whitelist", "file,pipe", "-show_streams", "-show_format", "-of", "json",
                                   str(path)], cwd=path.parent, timeout=300)
    try:
        found = json.JSONDecoder().raw_decode(done.stdout[done.stdout.index("{"):])[0]
    except ValueError:
        found = {}
    streams = found.get("streams", [])
    cover = [s for s in streams if s.get("disposition", {}).get("attached_pic")]
    video = [s for s in streams if s.get("codec_type") == "video" and s not in cover]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if not video and not audio:
        raise ConversionError("This file could not be read. It may be damaged or copy-protected.")
    return {"video": video[0] if video else None, "audio": audio, "cover": cover,
            "subtitles": [s for s in streams if s.get("codec_type") == "subtitle" and s.get("codec_name") in _TEXT_SUBTITLES],
            "seconds": _number(found.get("format", {}).get("duration"))}


def _number(value) -> float:
    try:
        return max(float(value), 0.0)
    except (TypeError, ValueError):
        return 0.0


def _filters(video: dict, tallest: int = 0) -> str:
    """Repairs every re-encoded picture needs: stripes, high dynamic range, odd sizes."""
    chain = []
    if video.get("field_order") in ("tt", "bb", "tb", "bt"):
        chain.append("bwdif=mode=send_field:deint=interlaced")
    if video.get("color_transfer") in ("arib-std-b67", "smpte2084"):  # iPhone HDR looks washed out otherwise
        chain.append("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
    if tallest:  # the shorter side counts, so that upright phone videos are treated alike
        chain.append(f"scale='if(gt(iw,ih),-2,min({tallest},iw))':'if(gt(iw,ih),min({tallest},ih),-2)'")
    return ",".join([*chain, "scale=trunc(iw/2)*2:trunc(ih/2)*2", "format=yuv420p"])


def _x264(crf: int) -> list[str]:
    return ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf)]


def _vp9(crf: int) -> list[str]:
    return ["-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0", "-row-mt", "1", "-deadline", "good", "-cpu-used", "4"]


def _picture(video: dict, target: str) -> list[str]:
    codec, plain = video.get("codec_name"), video.get("pix_fmt") in ("yuv420p", "yuvj420p")
    keep = {"mp4": codec == "h264" and plain, "mov": codec in ("h264", "hevc", "prores"), "mkv": True,
            "webm": codec in ("vp8", "vp9", "av1"), "mpg": codec == "mpeg2video", "wmv": codec in ("wmv2", "wmv3", "vc1"),
            "avi": codec == "mpeg4"}[target]
    if keep:
        return ["-c:v", "copy", *(["-tag:v", "hvc1"] if codec == "hevc" and target == "mov" else [])]
    encode = {"mp4": _x264(19), "mov": _x264(19), "webm": _vp9(30), "avi": ["-c:v", "mpeg4", "-vtag", "XVID", "-q:v", "3"],
              "wmv": ["-c:v", "wmv2", "-q:v", "3"], "mpg": ["-c:v", "mpeg2video", "-q:v", "3", "-maxrate", "15M", "-bufsize", "4M"]}[target]
    chain = _filters(video)
    if target == "mpg":  # it only knows a few speeds
        chain += ",fps=30000/1001" if not 24.9 < _speed(video) < 25.1 else ",fps=25"
    return [*encode, "-vf", chain]


def _speed(video: dict) -> float:
    top, _, bottom = str(video.get("avg_frame_rate", "")).partition("/")
    return _number(top) / (_number(bottom) or 1)


_SOUND = {  # codecs that may be copied, and how to encode the rest
    "mp4": ({"aac", "mp3", "ac3"}, ["-c:a", "aac", "-b:a", "256k"]), "mov": ({"aac", "mp3", "ac3", "alac"}, ["-c:a", "aac", "-b:a", "256k"]),
    "mkv": (None, []), "webm": ({"opus", "vorbis"}, ["-c:a", "libopus", "-b:a", "192k"]),
    "avi": ({"mp3", "ac3"}, ["-c:a", "libmp3lame", "-q:a", "0"]), "wmv": ({"wmav2", "wmapro"}, ["-c:a", "wmav2", "-b:a", "256k"]),
    "mpg": ({"mp2"}, ["-c:a", "mp2", "-b:a", "320k", "-ar", "48000", "-ac", "2"]),
    "mp3": ({"mp3"}, ["-c:a", "libmp3lame", "-q:a", "0"]), "m4a": ({"aac", "alac"}, ["-c:a", "aac", "-b:a", "256k"]),
    "aac": ({"aac"}, ["-c:a", "aac", "-b:a", "256k"]), "flac": ({"flac"}, ["-c:a", "flac"]),
    "ogg": ({"vorbis"}, ["-c:a", "libvorbis", "-q:a", "7"]), "opus": ({"opus"}, ["-c:a", "libopus", "-b:a", "192k"]),
    "wma": ({"wmav2", "wmapro"}, ["-c:a", "wmav2", "-b:a", "256k"]), "wav": (set(), []), "aiff": (set(), []),
}


def _sound(audio: dict, target: str) -> list[str]:
    copied, encode = _SOUND[target]
    if copied is None or audio.get("codec_name") in copied:
        return ["-c:a", "copy"]
    if target in ("wav", "aiff"):  # uncompressed: keep all the detail there is
        deep = _number(audio.get("bits_per_raw_sample") or audio.get("bits_per_sample")) > 16
        return ["-c:a", f"pcm_s{24 if deep else 16}{'le' if target == 'wav' else 'be'}"]
    if target in ("wma", "mp3", "aiff") and int(audio.get("channels") or 2) > 2:
        return [*encode, "-ac", "2"]
    return encode


def _gif(video: dict) -> list[str]:
    chain = _filters(video).rpartition(",")[0]
    return ["-filter_complex", f"[0:v:0]{chain},fps=12,scale='min(640,iw)':-2:flags=lanczos,split[a][b];"
                               "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a", "-loop", "0"]


def _go(path: Path, out: Path, kind: str, args: list[str], seconds: float, options) -> Path:
    report = out.parent / "progress.txt"
    finished = threading.Event()

    def watch() -> None:
        while not finished.wait(1.0):
            try:
                times = re.findall(r"out_time_us=(\d+)", report.read_text(errors="replace")[-2000:])
            except OSError:
                continue
            if times and seconds:
                options.progress(f"Making {kind.upper()}, {min(int(times[-1]) / 1e4 / seconds, 99):.0f}%")

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        with _slot:
            done = engines.run("ffmpeg", [*_CAREFUL, "-v", "error", "-progress", str(report), "-i", str(path), *args,
                                          "-map_chapters", "0", "-f", _MUXER.get(kind, kind), str(out)], cwd=out.parent, timeout=HOURS)
    finally:
        finished.set()
        watcher.join()
    if done.returncode or not out.is_file() or not out.stat().st_size:
        raise ConversionError("This file could not be converted. It may be damaged or use an unusual kind of video or sound.")
    return out


def _streams(found: dict, target: str) -> list[str]:
    """Which parts of the file to take along."""
    if target in AUDIO_OUT:
        covers = found["cover"][:1] if target in ("mp3", "m4a", "flac") else []
        return ["-map", "0:a:0", *(x for c in covers for x in ("-map", f"0:{c['index']}", "-c:v", "copy", "-disposition:v:0", "attached_pic"))]
    parts = ["-map", f"0:{found['video']['index']}", "-map", "0:a?" if target in ("mkv", "mp4", "mov") else "0:a:0?"]
    if target in ("mkv", "mp4", "mov"):
        for stream in found["subtitles"]:
            parts += ["-map", f"0:{stream['index']}"]
        if found["subtitles"]:
            parts += ["-c:s", "srt" if target == "mkv" else "mov_text"]
    return parts


def convert(source: str, target: str):
    def run(path: Path, folder: Path, options) -> Path:
        found = look(path)
        if target in AUDIO_OUT and not found["audio"]:
            raise ConversionError("This video has no sound to save.")
        if target not in AUDIO_OUT and not found["video"]:
            raise ConversionError("This file has sound only, so it can't become a video.")
        out = folder / f"{path.stem}.{target}"
        if target == "gif":
            if found["seconds"] > 60:
                options.notes.append("GIF files get very large, so only the first minute was used.")
            return _go(path, out, target, [*_gif(found["video"]), "-t", "60"], min(found["seconds"], 60), options)
        args = _streams(found, target)
        if target not in AUDIO_OUT:
            args += _picture(found["video"], target)
        if found["audio"]:
            args += _sound(found["audio"][0], target)
        if target in ("mp4", "mov", "m4a"):
            args += ["-movflags", "+faststart"]  # playback can start before all of it has loaded
        return _go(path, out, target, args, found["seconds"], options)
    return run


def shrink(kind: str):
    """The same kind of file, made smaller."""
    def run(path: Path, folder: Path, options) -> Path:
        found, strong = look(path), options.strong
        out = folder / f"{path.stem}.{kind}"
        if kind in AUDIO_IN:
            if not found["audio"]:
                raise ConversionError("This file has no sound in it.")
            rate = {"opus": ("96k", "48k"), "mp3": ("128k", "64k")}.get(kind, ("112k", "64k"))[strong]
            args = [*_streams(found, kind), *_sound({"channels": 3}, kind), "-b:a", rate]
            if "-q:a" in args:
                at = args.index("-q:a")
                del args[at:at + 2]
            return _go(path, out, kind, args, found["seconds"], options)
        if not found["video"]:
            raise ConversionError("This file has sound only. Convert it to MP3 or M4A instead.")
        shape = "mp4" if kind == "m4v" else kind
        encode = _vp9(42 if strong else 36) if kind == "webm" else _x264(29 if strong else 25)
        sound = ["-c:a", "libopus" if kind == "webm" else "aac", "-b:a", "80k" if strong else "128k", "-ac", "2"]
        args = [*_streams(found, shape), *encode, "-vf", _filters(found["video"], 720 if strong else 1080), *(sound if found["audio"] else [])]
        if shape in ("mp4", "mov"):
            args += ["-movflags", "+faststart"]
        return _go(path, out, kind, args, found["seconds"], options)
    return run
