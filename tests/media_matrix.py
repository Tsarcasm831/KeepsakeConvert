"""Try every video and audio conversion, and every "make smaller", for real.

    media_matrix.py FOLDER [video|audio|smaller]
"""
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from keepsakeconvert import convert, engines, formats, media  # noqa: E402

SECONDS = 4
MADE_BY = {  # for formats that are read but never written
    "m4v": ["-c:v", "libx264", "-c:a", "aac", "-f", "mp4"], "flv": ["-c:v", "libx264", "-c:a", "aac"],
    "ts": ["-c:v", "libx264", "-c:a", "aac", "-f", "mpegts"], "3gp": ["-c:v", "libx264", "-c:a", "aac"],
    "ogv": ["-c:v", "libtheora", "-c:a", "libvorbis"], "mpg": ["-c:v", "mpeg2video", "-c:a", "mp2", "-f", "mpeg"],
    "webm": ["-c:v", "libvpx-vp9", "-b:v", "1M", "-cpu-used", "8", "-c:a", "libopus"], "mkv": ["-c:v", "libx265", "-c:a", "flac"],
    "avi": ["-c:v", "mpeg4", "-q:v", "3", "-c:a", "libmp3lame"], "wmv": ["-c:v", "wmv2", "-c:a", "wmav2"],
    "aac": ["-f", "adts"], "mp3": ["-b:a", "320k"], "opus": ["-c:a", "libopus"], "ogg": ["-c:a", "libvorbis"], "m4a": ["-c:a", "aac", "-f", "ipod"],
}


def seeds(folder: Path) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    made = {}
    for kind in [*media.VIDEO_IN, *media.AUDIO_IN]:
        path = folder / f"sample.{kind}"
        if kind != "amr" and not path.exists():
            picture = ["-f", "lavfi", "-i", f"testsrc2=s=641x361:r=25:d={SECONDS}"] if kind in media.VIDEO_IN else []
            size = ["-vf", "scale=640:360", "-pix_fmt", "yuv420p"] if picture else []
            subprocess.run([engines.find("ffmpeg"), "-v", "error", "-y", *picture, "-f", "lavfi", "-i", f"sine=440:d={SECONDS}:r=48000",
                            *size, *MADE_BY.get(kind, []), str(path)], check=True)
        if path.exists():
            made[kind] = path
    return made


def check(result: Path, target: str, picture: bool) -> str:
    if formats.detect(result) != target:
        return f"looks like {formats.detect(result)}"
    if target == "gif":
        return ""
    found = media.look(result)
    length = found["seconds"]
    if target == "aac":  # raw AAC does not say how long it is, so play it through
        played = subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-i", str(result), "-f", "null", "-"],
                                capture_output=True, text=True, errors="replace").stderr
        hours, minutes, seconds = played.rsplit("time=", 1)[1].split()[0].split(":")
        length = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    if abs(length - SECONDS) > 0.6:
        return f"lasts {length:.1f} s"
    if bool(found["video"]) != picture or not found["audio"]:
        return "lost its picture or sound"
    level = subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-i", str(result), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                           capture_output=True, text=True, errors="replace").stderr
    volume = float(level.split("mean_volume:")[1].split()[0])
    if not -27 < volume < -15:
        return f"volume is {volume} dB"
    if picture:
        same = subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-i", str(result), "-f", "lavfi", "-i", f"testsrc2=s=641x361:r=25:d={SECONDS}",
                               "-lavfi", "[0:v]fps=25,scale=640:360[a];[1:v]scale=640:360[b];[a][b]ssim", "-t", "3", "-f", "null", "-"],
                              capture_output=True, text=True, errors="replace").stderr
        score = float(same.split("All:")[1].split()[0])
        if score < 0.85:
            return f"picture matches only {score:.2f}"
    return ""


def main() -> int:
    work, part = Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "all"
    have = seeds(work)
    pairs = [(s, t) for s in have for t in (convert.routes(s) if part != "smaller" else [])
             if part == "all" or (s in media.AUDIO_IN or t in media.AUDIO_OUT) == (part == "audio")]
    if part in ("all", "smaller"):
        pairs += [(s, convert.SMALLER) for s in have if convert.can_shrink(s)]

    def one(pair):
        source, target = pair
        try:
            made = convert.convert(have[source], source, target, work / f"{source}-{target}", convert.Options(strong=True))
            kind = source if target == convert.SMALLER else target
            why = "" if kind == "m4v" else check(made, kind, source in media.VIDEO_IN and kind not in media.AUDIO_OUT)
        except Exception as error:
            why = f"{type(error).__name__}: {error}"[:200]
        if why:
            print(f"FAILED {source} to {target}: {why}", flush=True)
        return why

    began = time.time()
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(one, pairs))
    print(f"{part}: {results.count('')} of {len(results)} worked in {time.time() - began:.0f}s")
    return any(results)


if __name__ == "__main__":
    sys.exit(main())
