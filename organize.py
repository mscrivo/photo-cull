"""Move photos/videos sitting loose in DIR into DIR/<year>/. Shows the plan and asks before moving.

    python organize.py DIR [--include-current-year]

The year comes from the date in the filename, else the photo's EXIF capture date, else the file's modified date
(not the created date, which on synced files is when they synced). The current year is left alone unless asked. A .mov
named like a photo (a Live Photo) goes where the photo goes. Never overwrites: a file whose name is taken stays where it is.
"""

import argparse
import os
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from PIL import Image

from cull import PHOTO, VIDEO


def year_of(path):
    for y, m, d in re.findall(r"(?<!\d)((?:19|20)\d\d)[-_]?(\d\d)[-_]?(\d\d)(?!\d)", path.name):
        try:
            return date(int(y), int(m), int(d)).year
        except ValueError:
            pass
    if path.suffix.lower() in PHOTO:
        try:
            with Image.open(path) as im:
                taken = str(im.getexif().get_ifd(0x8769).get(36867) or "")
        except Exception:  # unreadable photo: fall through to the modified date
            taken = ""
        if re.match(r"(19|20)\d\d:", taken):
            return int(taken[:4])
    return datetime.fromtimestamp(path.stat().st_mtime).year


def plan(root, include_current=False, today=None):
    """-> (moves, left) where left maps each unmoved file to the reason."""
    current, moves, left = (today or date.today()).year, [], {}
    media = [p for p in sorted(root.iterdir()) if p.is_file() and p.suffix.lower() in PHOTO | VIDEO]
    photos = {p.stem.lower(): p for p in media if p.suffix.lower() in PHOTO}
    movs = {p.stem.lower(): p for p in media if p.suffix.lower() == ".mov"}
    for p in media:
        stem = p.stem.lower()
        photo, mov = photos.get(stem), movs.get(stem)
        pair = [photo, mov] if photo and mov and p in (photo, mov) else [p]
        year = year_of(pair[0])
        folder, dest = root / str(year), root / str(year) / p.name
        if year > current or year == current and not include_current:
            left[p] = "current year" if year == current else "date is in the future"
        elif any((folder / x.name).exists() for x in pair):  # both halves move, or neither
            left[p] = f"{year} already has a file with this name"
        else:
            moves.append((p, dest))
    return moves, left


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir", type=Path)
    ap.add_argument("--include-current-year", action="store_true")
    a = ap.parse_args(argv)
    moves, left = plan(a.dir.resolve(strict=True), a.include_current_year)
    for why, n in Counter(left.values()).items():
        print(f"Leaving {n}: {why}")
    if not moves:
        return print("Nothing to sort into year folders.")
    for year, n in sorted(Counter(d.parent.name for _, d in moves).items()):
        print(f"{n} to move into {year}")
    if input("Move them? [y/N] ").strip().lower() != "y":
        return print("Nothing moved.")
    for src, dest in moves:
        dest.parent.mkdir(exist_ok=True)
        os.rename(src, dest)  # on Windows this fails rather than overwrite
    print(f"Moved {len(moves)} files.")


if __name__ == "__main__":
    main()
