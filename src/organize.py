"""Move photos/videos sitting loose in DIR into DIR/<year>/. Shows the plan and asks before moving.

    python src/organize.py DIR [--include-current-year]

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

from cull import MEDIA, PHOTO, exif_taken, ext


def year_of(path: Path) -> int:
    for y, m, d in re.findall(r"(?<!\d)((?:19|20)\d\d)[-_]?(\d\d)[-_]?(\d\d)(?!\d)", path.name):
        try:
            return date(int(y), int(m), int(d)).year
        except ValueError:
            pass
    if ext(path) in PHOTO:
        try:
            with Image.open(path) as im:
                taken = exif_taken(im) or ""
        except Exception:  # unreadable photo: fall through to the modified date
            taken = ""
        if re.match(r"(19|20)\d\d:", taken):
            return int(taken[:4])
    return datetime.fromtimestamp(path.stat().st_mtime).year


def plan(root: Path, include_current: bool = False) -> tuple[list[tuple[Path, Path]], dict[Path, str]]:
    """-> (moves, left) where left maps each unmoved file to the reason."""
    current = date.today().year
    moves, left = [], {}
    media = [p for p in sorted(root.iterdir()) if p.is_file() and ext(p) in MEDIA]
    photos = {p.stem.lower(): p for p in media if ext(p) in PHOTO}
    movs = {p.stem.lower(): p for p in media if ext(p) == ".mov"}
    for p in media:
        stem = p.stem.lower()
        photo, mov = photos.get(stem), movs.get(stem)
        pair = [photo, mov] if photo and mov and p in (photo, mov) else [p]
        year = year_of(pair[0])
        folder = root / str(year)
        if year > current:
            left[p] = "date is in the future"
        elif year == current and not include_current:
            left[p] = "current year"
        elif any((folder / x.name).exists() for x in pair):  # both halves move, or neither
            left[p] = f"{year} already has a file with this name"
        else:
            moves.append((p, folder / p.name))
    return moves, left


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir", type=Path)
    ap.add_argument("--include-current-year", action="store_true")
    a = ap.parse_args(argv)
    moves, left = plan(a.dir.resolve(strict=True), a.include_current_year)
    for why, n in Counter(left.values()).items():
        print(f"Leaving {n}: {why}")
    if not moves:
        print("Nothing to sort into year folders.")
        return
    for year, n in sorted(Counter(d.parent.name for _, d in moves).items()):
        print(f"{n} to move into {year}")
    if input("Move them? [y/N] ").strip().lower() != "y":
        print("Nothing moved.")
        return
    moved = 0
    for src, dest in moves:
        dest.parent.mkdir(exist_ok=True)
        if dest.exists():  # it appeared since the plan was made, and outside Windows a rename would overwrite it
            print(f"Leaving {src.name}: {dest.parent.name} already has a file with this name")
            continue
        os.rename(src, dest)
        moved += 1
    print(f"Moved {moved} files.")


if __name__ == "__main__":
    main()
