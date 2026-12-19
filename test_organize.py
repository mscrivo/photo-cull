import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import organize


def test():
    with tempfile.TemporaryDirectory() as t:
        d = Path(t).resolve()
        for n in (
            "2019-12-31 23.59.59.mp4",
            "PXL_20240501_101010.jpg",
            "2099-01-01 00.00.00.jpg",
            "IMG_1234.jpg",
            "20241399.jpg",
            "notes 2019-01-01.txt",
            "2018-05-05 01.01.01.jpg",
            f"{date.today()} 01.01.01.jpg",
        ):
            (d / n).write_bytes(n.encode())
        (d / "2018").mkdir()
        (d / "2018" / "2018-05-05 01.01.01.jpg").write_bytes(b"other")
        (d / "undated.mp4").write_bytes(b"x")
        os.utime(d / "undated.mp4", (datetime(2016, 6, 1).timestamp(),) * 2)
        for n in ("live.mov", "taken.mov", "2017/taken.mov"):  # modified in other years than the photos were taken
            (d / "2017").mkdir(exist_ok=True)
            (d / n).write_bytes(n.encode())
            os.utime(d / n, (datetime(2016, 6, 1).timestamp(),) * 2)
        ex = Image.Exif()
        ex.get_ifd(0x8769)[36867] = "2015:06:07 08:09:10"
        Image.new("RGB", (20, 20)).save(d / "exif.jpg", exif=ex)
        Image.new("RGB", (20, 20)).save(d / "live.heic", exif=ex)
        ex.get_ifd(0x8769)[36867] = "2017:06:07 08:09:10"
        Image.new("RGB", (20, 20)).save(d / "taken.heic", exif=ex)
        before = {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
        with patch("builtins.input", return_value=""):
            organize.main([str(d)])
        assert before == {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}, "moved without a yes"
        with patch("builtins.input", return_value="y"):
            organize.main([str(d)])
        got = {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}
        assert {
            "2019/2019-12-31 23.59.59.mp4",
            "2024/PXL_20240501_101010.jpg",
            "2015/exif.jpg",
            "2016/undated.mp4",
            "2015/live.heic",
            "2015/live.mov",
        } <= set(got), got
        assert {"taken.heic", "taken.mov", "2017/taken.mov"} <= set(got), "split a Live Photo"
        assert {
            "IMG_1234.jpg",
            "20241399.jpg",
            "notes 2019-01-01.txt",
            "2099-01-01 00.00.00.jpg",
            "2018-05-05 01.01.01.jpg",
            f"{date.today()} 01.01.01.jpg",
        } <= set(got), got
        assert got["2018/2018-05-05 01.01.01.jpg"] == b"other" and len(got) == len(before)
        assert any(p.name.startswith(str(date.today())) for p, _ in organize.plan(d, True)[0])
