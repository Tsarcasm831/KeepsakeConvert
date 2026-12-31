"""Try the conversions for real on generated samples (see main for how to run it)."""
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from keepsakeconvert import convert, formats  # noqa: E402

WORDS = "Kitten Жук 1942"


def seeds(folder: Path) -> dict[str, Path]:
    """Make small originals, then derive the other formats from them."""
    from openpyxl import Workbook
    from PIL import Image, ImageDraw, ImageFont
    out = {}
    md = folder / "sample.md"
    md.write_text(f"# {WORDS}\n\nA paragraph with **bold** text.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n", encoding="utf-8")
    out["md"] = md
    book = Workbook()
    book.active.append([WORDS, 3.5, "=1+1"])
    book.create_sheet("Second").append(["more", 2])
    out["xlsx"] = folder / "sample.xlsx"
    book.save(out["xlsx"])
    image = Image.new("RGB", (900, 260), "white")
    ImageDraw.Draw(image).text((40, 80), "Kitten 1942", fill="black", font=ImageFont.truetype("arial.ttf", 90))
    out["png"] = folder / "sample.png"
    image.save(out["png"])
    svg = folder / "sample.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"><rect width="200" height="100" fill="teal"/>'
                   '<text x="10" y="50">Kitten</text></svg>', encoding="utf-8")
    out["svg"] = svg
    return out


def check(path: Path, target: str) -> str:
    """Return a problem, or an empty string."""
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            return "" if archive.namelist() and archive.testzip() is None else "bad zip"
    kind = formats.detect(path, path.name)
    allowed = {target} | ({"mobi", "azw3"} if target in ("mobi", "azw3") else set())
    return "" if kind in allowed else f"looks like {kind}"


SEEDS = [  # each wave can run at once, using what the earlier ones made
    [("md", "docx"), ("md", "rst"), ("md", "tex"), ("md", "org"), ("xlsx", "xls"), ("xlsx", "ods"),
     ("svg", "odg"), ("png", "jpg"), ("png", "webp"), ("png", "gif"), ("png", "tiff"), ("png", "bmp"), ("png", "avif"),
     ("png", "ico")],
    [("docx", "doc"), ("docx", "odt"), ("docx", "rtf"), ("docx", "txt"), ("docx", "pdf"), ("docx", "html"), ("docx", "epub")],
    [("epub", "mobi"), ("epub", "azw3"), ("epub", "fb2"), ("pdf", "pptx")],
    [("pptx", "ppt"), ("pptx", "odp")],
]


def make_seeds(folder: Path) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    have = seeds(folder)

    def one(pair):
        source, target = pair
        try:
            made = convert.convert(have[source], source, target, folder / f"seed-{source}-{target}", convert.Options())
            have[target] = made.replace(folder / f"sample.{target}")
        except Exception as error:
            print(f"SEED FAILED {source} to {target}: {error}")
            return 1
        return 0

    bad = 0
    with ThreadPoolExecutor(6) as pool:
        for wave in SEEDS:
            bad += sum(pool.map(one, wave))
    (folder / "sample.csv").write_text("a,b\n1,Жук\n", encoding="utf-8")
    (folder / "sample.tsv").write_text("a\tb\n1\tЖук\n", encoding="utf-8")
    return bad


def main() -> int:
    """matrix.py seeds FOLDER, then matrix.py FOLDER ENGINE..., one process per engine if you like."""
    if sys.argv[1] == "seeds":
        return make_seeds(Path(sys.argv[2]))
    work, wanted = Path(sys.argv[1]), sys.argv[2:]
    have = {p.suffix[1:]: p for p in work.glob("sample.*")}
    if wanted[0] == "chains":  # every target once, from a source needing several steps
        pairs, seen = [], set()
        for source in ("odg", "xls", "ppt", "jpg", "md", "mobi", "csv", "doc"):
            for target, steps in convert.routes(source).items():
                if len(steps) > 1 and target not in seen:
                    seen.add(target)
                    pairs.append((source, target))
    else:
        pairs = [(s, t) for s in have for t, steps in convert.routes(s).items() if len(steps) == 1 and steps[0].engine in wanted]

    def one(pair):
        source, target = pair
        began = time.time()
        try:
            made = convert.convert(have[source], source, target, work / f"{source}-{target}", convert.Options(dpi=72))
            why = check(made, target)
        except Exception as error:
            why = f"{type(error).__name__}: {error}"[:160]
        if why:
            print(f"FAILED {source} to {target}: {why}")
        return time.time() - began, pair, why

    began = time.time()
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(one, pairs))
    slow = ", ".join(f"{s} to {t} {took:.0f}s" for took, (s, t), _ in sorted(results, reverse=True)[:3])
    print(f"{'+'.join(wanted)}: {sum(not r[2] for r in results)} of {len(results)} worked in {time.time() - began:.0f}s (slowest: {slow})")
    return any(r[2] for r in results)


if __name__ == "__main__":
    sys.exit(main())
