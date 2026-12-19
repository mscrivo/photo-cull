"""End-to-end check on generated media."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

import cull


def scene(seed):
    rng = np.random.default_rng(seed)
    im = Image.fromarray(rng.integers(0, 255, (12, 16, 3), dtype=np.uint8)).resize(
        (1600, 1200), Image.Resampling.NEAREST
    )
    fine = Image.fromarray(rng.integers(0, 255, (600, 800, 3), dtype=np.uint8)).resize((1600, 1200))
    return Image.blend(im, fine, 0.3)


def video(path, src, seconds):
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"{src}:d={seconds}",
            "-g",
            "15",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )


def test():
    with tempfile.TemporaryDirectory() as t:
        d, out = Path(t).resolve() / "in", Path(t).resolve() / "out"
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
        before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in d.rglob("*")}

        cull.main([str(d), "-o", str(out)])
        r = json.loads((out / "report.json").read_text("utf-8"))

        def name(p):
            return Path(p).relative_to(d).as_posix()

        poor = {name(p): w for p, w in r["poor"].items()}
        exact = [
            (name(g["keep"]), [name(x["path"]) for x in g["rejects"]]) for g in r["groups"] if g["kind"] == "exact"
        ]
        similar = [
            (name(g["keep"]), [name(x["path"]) for x in g["rejects"]]) for g in r["groups"] if g["kind"] == "similar"
        ]
        assert exact == [("album/a.jpg", ["a.jpg"])], exact
        assert ("album/a.jpg", ["a_small.jpg"]) in similar, similar
        assert poor["blurry.jpg"] == ["blurry"] and poor["dark.jpg"] == ["very dark"], poor
        assert poor["broken.jpg"] == poor["broken.mp4"] == ["damaged or unreadable"], poor
        assert poor["black.mp4"] == ["mostly black"] and poor["short.mp4"][0].startswith("very short"), poor
        assert "frozen picture" in poor["frozen.mp4"], poor
        assert not {"fine.jpg", "bokeh.jpg", "ok.mp4", "album/a.jpg"} & set(poor), poor
        assert before == {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in d.rglob("*")}, "scan changed the input"
        try:
            cull.main([str(d), "-o", str(d / "out")])
            raise AssertionError("accepted an output folder inside the input")
        except SystemExit:
            pass


def test_heic():
    with tempfile.TemporaryDirectory() as t:
        d, out = Path(t).resolve() / "in", Path(t).resolve() / "out"
        (d / "copy").mkdir(parents=True)
        ex = Image.Exif()
        ex.get_ifd(0x8769)[36867] = "2024:05:06 07:08:09"
        scene(1).save(d / "IMG_1.HEIC", exif=ex, quality=90)
        scene(1).resize((800, 600)).save(d / "sent.jpg")
        video(d / "IMG_1.MOV", "testsrc=s=640x480", 1)  # Live Photo: short, same name
        shutil.copy2(d / "IMG_1.HEIC", d / "copy" / "IMG_1.HEIC")  # its photo alone, filed deeper
        scene(2).filter(ImageFilter.GaussianBlur(12)).save(d / "IMG_2.heic")
        scene(3).save(d / "IMG_3.heic")
        video(d / "IMG_3.mov", "testsrc2=s=640x480", 8)  # real video, same name
        (d / "bad.heic").write_bytes(b"nope")
        cull.main([str(d), "-o", str(out)])
        r = json.loads((out / "report.json").read_text("utf-8"))

        def name(p):
            return Path(p).relative_to(d).as_posix()

        got = {(g["kind"], name(g["keep"]), *(name(x["path"]) for x in g["rejects"])) for g in r["groups"]}
        assert got == {("exact", "IMG_1.HEIC", "copy/IMG_1.HEIC"), ("similar", "IMG_1.HEIC", "sent.jpg")}, got
        assert {name(p): w for p, w in r["poor"].items()} == {
            "bad.heic": ["damaged or unreadable"],
            "IMG_2.heic": ["blurry"],
        }, r["poor"]
        assert {name(p): name(v) for p, v in r["live"].items()} == {"IMG_1.HEIC": "IMG_1.MOV"}, r["live"]
        assert r["files"][str(d / "IMG_1.HEIC")]["capture_time"] == "2024:05:06 07:08:09"
        assert str(d / "IMG_3.mov") in r["files"] and len(list((out / "heic-previews").iterdir())) == 4


def test_unsure():
    m = {
        n: {"w": 10, "h": 10, "taken": t, "sharp": s}
        for n, t, s in [
            ("a", "2020:01:01 10:00:00", 9),
            ("b", "2020:01:01 10:00:05", 5),
            ("c", "2021:01:01 10:00:00", 5),
        ]
    }
    (g,) = cull.decide(dict.fromkeys(m, 1), m, [], [["a", "b", "c"]])
    assert g["keep"] == "a" and [bool(r.get("unsure")) for r in g["rejects"]] == [False, True], g
