import os
from datetime import date, datetime
from unittest.mock import patch

from PIL import ExifTags, Image

import organize

MODIFIED = datetime(2016, 6, 1).timestamp()


def add(path, data=b"x"):
    """A file that was last changed in 2016."""
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (MODIFIED, MODIFIED))


def photo(path, taken):
    exif = Image.Exif()
    exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = taken
    Image.new("RGB", (20, 20)).save(path, exif=exif)


def contents(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def sort(folder, answer="y"):
    """-> what is in the folder afterwards. Nothing may be lost or changed on the way."""
    before = contents(folder)
    with patch("builtins.input", return_value=answer):
        organize.main([str(folder)])
    after = contents(folder)
    assert sorted(before.values()) == sorted(after.values())
    return after


def test_asks_first(tmp_path):
    add(tmp_path / "2019-12-31 23.59.59.mp4")
    assert set(sort(tmp_path, answer="")) == {"2019-12-31 23.59.59.mp4"}, "moved without a yes"


def test_year(tmp_path):
    """From the name, else the capture date, else the modified date."""
    add(tmp_path / "2019-12-31 23.59.59.mp4")
    add(tmp_path / "PXL_20240501_101010.jpg")
    photo(tmp_path / "exif.jpg", "2015:06:07 08:09:10")
    add(tmp_path / "undated.mp4")
    add(tmp_path / "IMG_1234.jpg")  # a number that is no date, in a photo that can't be read
    add(tmp_path / "20241399.jpg")
    assert set(sort(tmp_path)) == {
        "2019/2019-12-31 23.59.59.mp4",
        "2024/PXL_20240501_101010.jpg",
        "2015/exif.jpg",
        "2016/undated.mp4",
        "2016/IMG_1234.jpg",
        "2016/20241399.jpg",
    }


def test_left_alone(tmp_path):
    today = f"{date.today()} 01.01.01.jpg"
    names = {"notes 2019-01-01.txt", "2099-01-01 00.00.00.jpg", today}
    for n in names:
        add(tmp_path / n)
    assert set(sort(tmp_path)) == names
    assert [p.name for p, _ in organize.plan(tmp_path, True)[0]] == [today]  # unless asked


def test_never_overwrites(tmp_path):
    name = "2018-05-05 01.01.01.jpg"
    add(tmp_path / name, b"loose")
    add(tmp_path / "2018" / name, b"other")
    assert sort(tmp_path) == {name: b"loose", f"2018/{name}": b"other"}


def test_live_photo_stays_together(tmp_path):
    photo(tmp_path / "live.heic", "2015:06:07 08:09:10")
    add(tmp_path / "live.mov")  # modified in another year than the photo was taken
    photo(tmp_path / "taken.heic", "2017:06:07 08:09:10")
    add(tmp_path / "taken.mov")
    add(tmp_path / "2017" / "taken.mov", b"other")  # in the way of one half, so neither moves
    assert set(sort(tmp_path)) == {"2015/live.heic", "2015/live.mov", "taken.heic", "taken.mov", "2017/taken.mov"}
