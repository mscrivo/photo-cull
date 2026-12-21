"""Prepare a script that moves the Google Photos copies of quarantined files to Google's trash.

    python src/google_photos.py QUARANTINEDIR LIBRARYDIR

Writes QUARANTINEDIR/google-photos.js and copies it to the clipboard, to paste into the browser console on
photos.google.com. It holds only file fingerprints (SHA-1), and matches only byte-identical originals.
"""

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cull import AnyPath, media_in


def fingerprint(path: AnyPath) -> str:
    with open(path, "rb") as f:
        return base64.b64encode(hashlib.file_digest(f, "sha1").digest()).decode()


def to_trash(quarantine: Path, library: Path) -> tuple[list[str], int]:
    """-> (fingerprints to trash, number skipped because an identical file is still in the library)."""
    log = json.loads((quarantine / "log.json").read_text("utf-8"))
    gone = [m["to"] for b in log for m in b["moves"] if os.path.exists(m["to"])]
    sizes = defaultdict(list)
    for p in media_in(library):
        sizes[p.stat().st_size].append(p)
    if not sizes:
        raise SystemExit("No photos found in LIBRARYDIR, so kept copies can't be protected")
    # Google stores identical files once, so trashing a quarantined duplicate would lose the copy that was kept
    twins = [p for size in {os.path.getsize(g) for g in gone} for p in sizes[size]]
    with ThreadPoolExecutor(8) as ex:
        kept, prints = set(ex.map(fingerprint, twins)), list(ex.map(fingerprint, gone))
    return sorted(set(prints) - kept), sum(h in kept for h in prints)


def copy(text: str) -> bool:
    """Put text on the clipboard. -> whether that worked"""
    own = {"win32": [["clip"]], "darwin": [["pbcopy"]]}
    tools = own.get(sys.platform, [["wl-copy"], ["xclip", "-selection", "clipboard"]])
    return any(
        shutil.which(cmd[0])
        and subprocess.run(cmd, input=text.encode("ascii"), stderr=subprocess.DEVNULL).returncode == 0
        for cmd in tools
    )


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("quarantine", type=Path)
    ap.add_argument("library", type=Path)
    a = ap.parse_args(argv)
    hashes, skipped = to_trash(a.quarantine.resolve(strict=True), a.library.resolve(strict=True))
    js = (Path(__file__).parent / "google_photos.js").read_text("utf-8").replace("/*HASHES*/", json.dumps(hashes)[1:-1])
    out = a.quarantine / "google-photos.js"
    out.write_text(js, "utf-8")
    print(
        f"{len(hashes)} files to look for in Google Photos. "
        f"Left out {skipped} whose identical copy is still in the library.\nWrote {out}"
    )
    print(
        "Copied to the clipboard."
        if copy(js)
        else "Could not copy it to the clipboard. Open that file and copy its text."
    )


if __name__ == "__main__":
    main()
