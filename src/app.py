"""Choose a folder, then scan and review it. Started by photo-cull.cmd on Windows and photo-cull.sh elsewhere.

uv run src/app.py [FOLDER] [--sort-by-year] [--port N]
"""

import argparse
import contextlib
import ctypes
import socket
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import cull
import organize
import review

DOCS = Path.home() / "Documents"
REPORT, QUARANTINE = DOCS / "photo-cull-report", DOCS / "photo-cull-quarantine"
LAST = REPORT / "last-folder.txt"


def problem(folder: Path) -> str | None:
    """Why this folder can't be used, or None."""
    if not folder.is_dir():
        return f"{folder} is not a folder."
    if cull.in_apple_photos(folder.resolve()):
        return "That is an Apple Photos library, which photo-cull can't use. Choose an ordinary folder with photos."
    folder, own = folder.resolve(), (REPORT.resolve(), QUARANTINE.resolve())
    if any(folder.is_relative_to(p) for p in own):
        return "That is one of photo-cull's own folders. Choose the folder with your photos."
    if any(p.is_relative_to(folder) for p in own):
        return f"{folder} contains photo-cull's own folders in {DOCS}. Choose a folder with just your photos."


def start_folder() -> Path:
    """Where the picker opens: the last folder used, else a likely place for photos."""
    last = [Path(LAST.read_text("utf-8"))] if LAST.exists() else []
    home = Path.home()
    places = [*last, home / "Dropbox" / "Camera Uploads", home / "OneDrive" / "Pictures", home / "Pictures", home]
    return next(p for p in places if p.is_dir())


def pick() -> Path:
    import tkinter
    from tkinter import filedialog, messagebox

    if sys.platform == "win32":  # otherwise Windows stretches the picker, which blurs it on scaled displays
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per monitor, v2
    try:
        root = tkinter.Tk()
    except tkinter.TclError as e:  # Linux without a desktop, such as over SSH
        sys.exit(f"Can't open a window to choose a folder ({e}). Add the folder to the command instead.")
    root.withdraw()
    title = "Choose the folder with your photos"
    # a Mac would attach the windows to the hidden one, and shows a message instead of a title
    mac = sys.platform == "darwin"
    owner: dict[str, Any] = {} if mac else {"parent": root}
    text: dict[str, Any] = {"message" if mac else "title": title}
    root.attributes("-topmost", True)  # otherwise it can open behind the console
    start = start_folder()
    try:
        while chosen := filedialog.askdirectory(initialdir=start, mustexist=True, **owner, **text):
            if not (why := problem(Path(chosen))):
                return Path(chosen)
            messagebox.showerror("photo-cull", why, **owner)
    finally:
        root.destroy()
    sys.exit("No folder chosen.")


def pick_apart() -> Path:
    """pick() in a process of its own. A Mac counts a process that has shown a window as an app from then on, and as
    hung (the beach ball) when it goes on to scan and serve the review instead of answering."""
    with ProcessPoolExecutor(1) as ex:
        return ex.submit(pick).result()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", type=Path)
    ap.add_argument("--sort-by-year", action="store_true", help="first offer to move loose files into year folders")
    ap.add_argument("--port", type=int, default=review.PORT)
    ap.add_argument("--version", action="version", version=review.VERSION)
    a = ap.parse_args(argv)
    with socket.socket() as s:  # a new scan would replace the report under an open review
        if s.connect_ex(("127.0.0.1", a.port)) == 0:
            sys.exit("A review is already open. Close its window first, then try again.")
    if a.folder and (why := problem(a.folder)):
        sys.exit(why)
    folder = (a.folder or (pick_apart if sys.platform == "darwin" else pick)()).resolve()
    REPORT.mkdir(parents=True, exist_ok=True)
    LAST.write_text(str(folder), "utf-8")
    print(f"photo-cull {review.VERSION}\nPhotos: {folder}\n")
    # needs the report that the scan is about to replace; without a usable one there is nothing to adopt
    with contextlib.suppress(OSError, ValueError, KeyError):
        review.adopt_log(REPORT, QUARANTINE)
    if a.sort_by_year:  # before the scan, which records where every file is
        organize.main([str(folder)])
        print()
    print("Scanning. The first time can take a while; this changes nothing.", flush=True)
    cull.main([str(folder), "-o", str(REPORT)])
    print("\nOpening the review in your browser. Keep this window open until you're done.", flush=True)
    review.main([str(REPORT), "-q", str(QUARANTINE), "-p", str(a.port)])


if __name__ == "__main__":
    main()
