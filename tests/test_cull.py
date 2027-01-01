"""End-to-end check on generated media."""

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from PIL import ExifTags, Image, ImageFilter

import cull


def scene(seed):
    rng = np.random.default_rng(seed)
    im = Image.fromarray(rng.integers(0, 255, (12, 16, 3), dtype=np.uint8)).resize(
        (1600, 1200), Image.Resampling.NEAREST
    )
    fine = Image.fromarray(rng.integers(0, 255, (600, 800, 3), dtype=np.uint8)).resize((1600, 1200))
    return Image.blend(im, fine, 0.3)


def video(path, src, seconds):
    encode = f"ffmpeg -v error -y -f lavfi -i {src}:d={seconds} -g 15 -pix_fmt yuv420p"
    subprocess.run([*encode.split(), path], check=True)


def scan(folder, out):
    """Run cull.py. -> its report, and a function that shortens the paths in it"""
    cull.main([str(folder), "-o", str(out)])
    report = json.loads((out / "report.json").read_text("utf-8"))
    assert report["folders"] == [str(folder)]
    return report, lambda p: Path(p).relative_to(folder).as_posix()


def grouped(report, kind, name):
    return [(name(g["keep"]), [name(r["path"]) for r in g["rejects"]]) for g in report["groups"] if g["kind"] == kind]


@pytest.fixture(scope="module")
def scanned(tmp_path_factory):
    """One scan of a bit of everything. -> its report, a function that shortens the paths in it, and the folder"""
    t = tmp_path_factory.mktemp("scanned").resolve()
    d, out = t / "in", t / "out"
    (d / "album").mkdir(parents=True)
    a, b = scene(1), scene(2)
    a.save(d / "a.jpg", quality=95)
    shutil.copy2(d / "a.jpg", d / "album" / "a.jpg")
    a.resize((800, 600)).save(d / "a_small.jpg")
    b.save(d / "fine.jpg")
    scene(3).filter(ImageFilter.GaussianBlur(12)).save(d / "blurry.jpg")
    bokeh = scene(4)
    soft = bokeh.filter(ImageFilter.GaussianBlur(12))
    soft.paste(bokeh.crop((500, 300, 1100, 900)), (500, 300))
    soft.save(d / "bokeh.jpg")
    scene(5).point(lambda v: v // 12).save(d / "dark.jpg")
    (d / "broken.jpg").write_bytes((d / "fine.jpg").read_bytes()[:20000])
    video(d / "ok.mp4", "testsrc2=s=640x480", 5)
    video(d / "short.mp4", "testsrc=s=640x480", 1)
    video(d / "black.mp4", "color=black:s=640x480", 5)
    video(d / "frozen.mp4", "smptebars=s=640x480", 5)
    (d / "broken.mp4").write_bytes(b"not a video")
    library = d / "Photos Library.photoslibrary" / "originals"
    library.mkdir(parents=True)
    shutil.copy2(d / "a.jpg", library / "a.jpg")  # Apple Photos looks after its own files
    (d / "._a.jpg").write_bytes(b"Mac OS X")  # what a Mac leaves beside a.jpg on some drives

    def state():
        return {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in d.rglob("*")}

    before = state()
    r, name = scan(d, out)
    assert before == state(), "scan changed the input"
    return r, name, d


@pytest.fixture
def poor(scanned):
    r, name, _ = scanned
    return {name(p): w for p, w in r["poor"].items()}


def test_skips_what_others_look_after(scanned):
    r, name, _ = scanned
    assert not {"._a.jpg", "Photos Library.photoslibrary/originals/a.jpg"} & {name(p) for p in r["files"]}


def test_identical_files(scanned):
    r, name, _ = scanned
    assert grouped(r, "exact", name) == [("album/a.jpg", ["a.jpg"])]


def test_smaller_copy(scanned):
    r, name, _ = scanned
    assert ("album/a.jpg", ["a_small.jpg"]) in grouped(r, "similar", name)


def test_poor_photos(poor):
    assert poor["blurry.jpg"] == ["blurry"] and poor["dark.jpg"] == ["very dark"], poor


def test_poor_videos(poor):
    assert poor["black.mp4"] == ["mostly black"] and poor["short.mp4"][0].startswith("very short"), poor
    assert "frozen picture" in poor["frozen.mp4"], poor


def test_damaged_files(poor):
    assert poor["broken.jpg"] == poor["broken.mp4"] == ["damaged or unreadable"], poor


def test_good_files_are_not_poor(poor):
    assert not {"fine.jpg", "bokeh.jpg", "ok.mp4", "album/a.jpg"} & set(poor), poor


def test_report_must_be_elsewhere(scanned):
    _, _, d = scanned
    with pytest.raises(SystemExit, match="must be outside"):
        cull.main([str(d), "-o", str(d / "out")])


def measure(folder, cache):
    """Run only the first step of a scan. -> {file name: metrics}"""
    stats = {str(p): p.stat() for p in sorted(folder.iterdir())}
    return {Path(p).name: m for p, m in cull.score(stats, cache).items()}


def test_damaged_cache(tmp_path):
    d, cache = tmp_path / "in", tmp_path / "cache.json"
    d.mkdir()
    scene(1).save(d / "a.jpg")
    for text in ('{"1|a.jpg|5|5": {"w": 1', "", "[]"):
        cache.write_text(text, "utf-8")
        assert measure(d, cache)["a.jpg"]["w"] == 1600
        assert len(json.loads(cache.read_text("utf-8"))) == 1


def test_saved_while_measuring(tmp_path):
    """Closing the window stops the scan at once, so finished work has to be on disk before the end."""
    d, cache = tmp_path / "in", tmp_path / "cache.json"
    d.mkdir()
    for n in range(3):
        scene(n).resize((80, 60)).save(d / f"{n}.jpg")
    saved = []

    def watched(what, results, total):
        for result in results:
            yield result
            if what == "photos":
                saved.append(len(json.loads(cache.read_text("utf-8"))))

    with patch("cull.SAVE_SECONDS", -1), patch("cull.progress", watched):
        measure(d, cache)
    assert saved == [1, 2, 3]


def test_unreadable_is_retried(tmp_path):
    d, cache = tmp_path / "in", tmp_path / "cache.json"
    d.mkdir()
    scene(1).save(d / "a.jpg")
    (s,) = [p.stat() for p in d.iterdir()]
    key = f"{cull.CACHE_VERSION}|{d / 'a.jpg'}|{s.st_size}|{s.st_mtime_ns}"
    cache.write_text(json.dumps({key: {"error": "too big for an older version"}}), "utf-8")
    assert "error" not in measure(d, cache)["a.jpg"]


def test_very_large(tmp_path):
    """Some phones make 200-megapixel photos, which are more than Pillow and czkawka accept by default."""
    d, out = tmp_path.resolve() / "in", tmp_path.resolve() / "out"
    d.mkdir()
    scene(1).save(d / "small.jpg")
    scene(1).resize((16320, 12240)).save(d / "huge.jpg", quality=80)
    scene(2).save(d / "small2.jpg")
    scene(2).resize((12000, 9000)).save(d / "large.jpg", quality=80)  # czkawka reads both this and its preview
    r, name = scan(d, out)
    similar = sorted(grouped(r, "similar", name))
    assert similar == [("huge.jpg", ["small.jpg"]), ("large.jpg", ["small2.jpg"])], similar
    assert not {"huge.jpg", "large.jpg"} & {name(p) for p, why in r["poor"].items() if "damaged or unreadable" in why}


def test_heic(tmp_path):
    d, out = tmp_path.resolve() / "in", tmp_path.resolve() / "out"
    (d / "copy").mkdir(parents=True)
    ex = Image.Exif()
    ex.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = "2024:05:06 07:08:09"
    scene(1).save(d / "IMG_1.HEIC", exif=ex, quality=90)
    scene(1).resize((800, 600)).save(d / "sent.jpg")
    video(d / "IMG_1.MOV", "testsrc=s=640x480", 1)  # Live Photo: short, same name
    shutil.copy2(d / "IMG_1.HEIC", d / "copy" / "IMG_1.HEIC")  # its photo alone, filed deeper
    scene(2).filter(ImageFilter.GaussianBlur(12)).save(d / "IMG_2.heic")
    scene(3).save(d / "IMG_3.heic")
    video(d / "IMG_3.mov", "testsrc2=s=640x480", 8)  # real video, same name
    (d / "bad.heic").write_bytes(b"nope")
    r, name = scan(d, out)
    assert grouped(r, "exact", name) == [("IMG_1.HEIC", ["copy/IMG_1.HEIC"])], r["groups"]
    assert grouped(r, "similar", name) == [("IMG_1.HEIC", ["sent.jpg"])], r["groups"]
    assert {name(p): w for p, w in r["poor"].items()} == {
        "bad.heic": ["damaged or unreadable"],
        "IMG_2.heic": ["blurry"],
    }, r["poor"]
    assert {name(p): name(v) for p, v in r["live"].items()} == {"IMG_1.HEIC": "IMG_1.MOV"}, r["live"]
    assert r["files"][str(d / "IMG_1.HEIC")]["capture_time"] == "2024:05:06 07:08:09"
    assert str(d / "IMG_3.mov") in r["files"] and len(list((out / "heic-previews").iterdir())) == 4


def test_webp(tmp_path):
    d, out = tmp_path.resolve() / "in", tmp_path.resolve() / "out"
    (d / "copy").mkdir(parents=True)
    ex = Image.Exif()
    ex.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = "2024:05:06 07:08:09"
    scene(1).save(d / "taken.jpg", exif=ex, quality=95)
    scene(1).save(d / "converted.webp", lossless=True)
    scene(2).save(d / "saved.WEBP", exif=ex)
    shutil.copy2(d / "saved.WEBP", d / "copy" / "saved.WEBP")
    scene(3).filter(ImageFilter.GaussianBlur(12)).save(d / "blurry.webp")
    (d / "bad.webp").write_bytes(b"nope")
    r, name = scan(d, out)
    assert grouped(r, "exact", name) == [("copy/saved.WEBP", ["saved.WEBP"])], r["groups"]
    assert grouped(r, "similar", name) == [("taken.jpg", ["converted.webp"])], r["groups"]
    assert {name(p): w for p, w in r["poor"].items()} == {
        "bad.webp": ["damaged or unreadable"],
        "blurry.webp": ["blurry"],
    }, r["poor"]
    assert r["files"][str(d / "copy" / "saved.WEBP")]["capture_time"] == "2024:05:06 07:08:09"
    assert cull.thumb_path(str(d / "converted.webp"), out).exists()


def test_unsure():
    m: dict[str, cull.Metrics] = {
        n: {"w": 10, "h": 10, "taken": t, "sharp": s}
        for n, t, s in [
            ("a", "2020:01:01 10:00:00", 9),
            ("b", "2020:01:01 10:00:05", 5),
            ("c", "2021:01:01 10:00:00", 5),
        ]
    }
    (g,) = cull.decide(dict.fromkeys(m, 1), m, [], [["a", "b", "c"]])
    assert g["keep"] == "a" and [bool(r.get("unsure")) for r in g["rejects"]] == [False, True], g


def test_no_capture_date():
    """Photos that were sent or edited often lose their date. That says nothing about whether they match."""
    m: dict[str, cull.Metrics] = {
        "dated.jpg": {"w": 10, "h": 10, "taken": "2020:01:01 10:00:00", "sharp": 9},
        "big.jpg": {"w": 20, "h": 20, "taken": None, "sharp": 9},
        "small.jpg": {"w": 5, "h": 5, "taken": None, "sharp": 9},
    }
    for names, keep in ((["dated.jpg", "big.jpg"], "big.jpg"), (["dated.jpg", "small.jpg"], "dated.jpg")):
        (g,) = cull.decide(dict.fromkeys(m, 1), m, [], [names])
        assert g["keep"] == keep and [r["why"] for r in g["rejects"]] == ["similar shot"], g
    assert cull.gap_label([cull.when(p, m[p]) for p in m]) == "unknown"


def test_progress(capsys):
    assert list(cull.progress("photos", iter("abc"), 3)) == ["a", "b", "c"]
    assert list(cull.progress("photos", iter(""), 0)) == []
    assert capsys.readouterr().out == "  photos: 3 done\n"  # one plain line when the output goes to a file
    with patch("sys.stdout.isatty", return_value=True), patch("time.monotonic", side_effect=[0, 60, 120, 180]):
        list(cull.progress("photos", iter("abc"), 3))
    lines = [line.rstrip() for line in capsys.readouterr().out.split("\r")]
    assert lines[1:] == [
        "  photos: 0 of 3",
        "  photos: 1 of 3, about 2 min left",
        "  photos: 2 of 3, about 1 min left",
        "  photos: 3 of 3, about 1 min left",
        "  photos: 3 done",
    ], lines
