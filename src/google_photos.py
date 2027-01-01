"""Prepare the script that moves the Google Photos copies of quarantined files to Google's trash.

The review page copies it to the clipboard, for the user to paste into the browser console on photos.google.com: no
website can do that for them. It holds only file fingerprints (SHA-1), and matches only byte-identical originals.
"""

import base64
import hashlib
import json
import os
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypedDict

from cull import AnyPath, media_in


class Prepared(TypedDict):
    script: str
    files: int  # to look for
    kept: int  # left out, because an identical file is still in the library
    elsewhere: int  # left out, because they came from a folder that can't be checked for identical files


def fingerprint(path: AnyPath) -> str:
    with open(path, "rb") as f:
        return base64.b64encode(hashlib.file_digest(f, "sha1").digest()).decode()


def prepare(quarantined: Iterable[tuple[str, str]], folders: list[Path]) -> Prepared:
    """`quarantined` are (original path, where it is now), and `folders` are those of the latest scan."""
    now = list(quarantined)
    gone = [to for original, to in now if any(Path(original).is_relative_to(f) for f in folders)]
    sizes = defaultdict(list)
    for folder in folders:
        found = list(media_in(folder))  # not from the report: files may have been added or put back since the scan
        if not found:  # such as a drive that is no longer connected
            raise ValueError(f"No photos found in {folder}, so the copies you kept can't be protected.")
        for p in found:
            sizes[p.stat().st_size].append(p)
    # Google stores identical files once, so trashing a quarantined duplicate would lose the copy that was kept
    twins = [p for size in {os.path.getsize(g) for g in gone} for p in sizes[size]]
    with ThreadPoolExecutor(8) as ex:
        kept, prints = set(ex.map(fingerprint, twins)), list(ex.map(fingerprint, gone))
    hashes = sorted(set(prints) - kept)
    template = (Path(__file__).parent / "google_photos.js").read_text("utf-8")
    return {
        "script": template.replace("/*HASHES*/", json.dumps(hashes)[1:-1]),
        "files": len(hashes),
        "kept": sum(h in kept for h in prints),
        "elsewhere": len(now) - len(gone),
    }
