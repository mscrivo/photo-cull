"""Review cull.py's suggestions in the browser and move the ticked files to a quarantine folder.

    python src/review.py REPORTDIR -q QUARANTINEDIR

Files are only ever moved, never deleted. QUARANTINEDIR/log.json records every move, and Undo reverses them.
REPORTDIR/photo-cull.db remembers what was kept, so that it is not suggested again after another scan.
Keep QUARANTINEDIR outside any synced folder (Dropbox, OneDrive...), or the files stay in the cloud.
"""

import argparse
import bisect
import hashlib
import io
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import tomllib
import webbrowser
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
from pathlib import Path
from typing import Any, NotRequired, TypedDict
from urllib.parse import parse_qs

import numpy as np
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from PIL import Image, ImageOps

import cull
import google_photos
from cull import AnyPath, FileInfo, digest, ext
from database import Database, Kept

VERSION = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text("utf-8"))["project"]["version"]
PAGE = 40  # groups (or single files) per page
PORT = 8765
SKIM = 100  # files per page in the quarantine tab
# A "better shot" of a poor photo was taken this close to it, looks this alike (0-1) and is this much sharper.
# Measured on 11k photos: 79% of shots within 3s score above 0.65, and 1% of unrelated ones.
NEAR, ALIKE, SHARPER = timedelta(seconds=60), 0.65, 1.5
TITLES = {"exact": "Exact duplicates", "similar": "Similar shots", "poor": "Poor quality"}
CHUNK = 4 << 20  # video is served in pieces this big
MEDIA_CACHE = "private, max-age=600"

WEB = Path(__file__).parent / "web"
ASSETS = {
    "/web/review.css": (WEB / "review.css", "text/css; charset=utf-8"),
    "/web/review.js": (WEB / "review.js", "text/javascript; charset=utf-8"),
}
CSP = "default-src 'self'; frame-ancestors 'none'"  # nothing inline and nothing from other sites can run
TEMPLATES = Environment(
    loader=FileSystemLoader(WEB), autoescape=True, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True
)

Better = list[tuple[str, float]]  # sharper photos of the same scene, with how many seconds apart they were taken


class Item(TypedDict):
    """One thing to decide: a group of the report, or a single poor photo or video."""

    key: str
    kind: str  # exact, similar or poor
    paths: list[str]
    why: dict[str, str]  # of the files suggested for removal
    unsure: list[str]


class Waiting(Item):
    """An item that still has something to decide. `paths` has only the files that are still there."""

    kept_before: list[str]


Move = TypedDict("Move", {"from": str, "to": str, "with": NotRequired[str]})  # with: the photo this video belongs to


class Batch(TypedDict):
    """An entry of log.json: what was removed from one page."""

    id: str
    moves: list[Move]
    reviewed: NotRequired[list[str]]  # see adopt_log


class Moved(TypedDict):
    moved: int
    failed: list[str]


def signature(path: AnyPath) -> np.ndarray | None:
    """The photo shrunk to 20x20 colours, where blur no longer matters. None if unreadable."""
    try:
        with Image.open(path) as im:
            im.draft("RGB", (128, 128))
            im = ImageOps.exif_transpose(im).convert("RGB").resize((20, 20), Image.Resampling.BOX)
            return np.asarray(im, dtype=np.float32)
    except Exception:  # any decode failure means it can't be compared
        return None


def alike(a: np.ndarray, b: np.ndarray, shift: int = 3) -> float:
    """Best correlation of two signatures, allowing for the camera having moved a little."""
    best, n = 0.0, len(a)
    for dy in range(-shift, shift + 1):
        for dx in range(-shift, shift + 1):
            x = a[max(0, dy) : n + min(0, dy), max(0, dx) : n + min(0, dx)]
            y = b[max(0, -dy) : n + min(0, -dy), max(0, -dx) : n + min(0, -dx)]
            x, y = x - x.mean((0, 1)), y - y.mean((0, 1))
            d = float(np.sqrt((x * x).sum() * (y * y).sum()))
            best = max(best, float((x * y).sum()) / d if d else 0.0)
    return best


def open_file(path: str) -> None:
    """Show a file in the program the user has chosen for its type, or a folder in the file manager."""
    if sys.platform == "win32":
        os.startfile(path)
    else:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# How the folders of cloud services start, as written by their apps
SYNCED = {"onedrive": "OneDrive", "dropbox": "Dropbox", "google drive": "Google Drive", "googledrive": "Google Drive"}
SYNCED |= {"mobile documents": "iCloud", "iclouddrive": "iCloud", "nextcloud": "Nextcloud"}


def sync_note(quarantine: Path) -> str:
    """What to tell someone whose quarantine syncs to a cloud service, where it goes on using space. Empty if it doesn't."""
    still = "removed files keep using space there until you empty the quarantine."
    for part in quarantine.parts:
        for start, service in SYNCED.items():
            if part.lower().startswith(start):
                return f"This folder seems to sync to {service}, so {still}"
    # there is no reliable way to ask a Mac whether it does this
    if sys.platform == "darwin" and quarantine.is_relative_to(Path.home().resolve() / "Documents"):
        return f"If iCloud syncs your Documents folder, {still}"
    return ""


class NothingLeft(ValueError):
    """The move would leave no copy of some photos, so the user has to confirm it."""


def readable_size(size: int) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"


def item_key(kind: str, paths: list[str]) -> str:
    return hashlib.sha1("\n".join([kind, *paths]).encode()).hexdigest()


class Review:
    def __init__(self, report: AnyPath, quarantine: AnyPath) -> None:
        self.report, self.quarantine = Path(report).resolve(), Path(quarantine).resolve()
        self.sync_note = sync_note(self.quarantine)
        data = json.loads((self.report / "report.json").read_text("utf-8"))
        self.files: dict[str, FileInfo] = data["files"]
        self.folders = [Path(f) for f in data.get("folders", [])]  # missing up to 0.10.0
        self.ids = {digest(p): p for p in self.files}
        if any(self.quarantine.is_relative_to(d) for d in {Path(p).parent for p in self.files}):
            raise SystemExit("The quarantine folder must be outside the scanned folders")
        self.items: list[Item] = [
            {
                "key": item_key(g["kind"], cull.members(g)),
                "kind": g["kind"],
                "paths": cull.members(g),
                "why": {r["path"]: r["why"] for r in g["rejects"]},
                "unsure": [r["path"] for r in g["rejects"] if r.get("unsure")],
            }
            for g in data["groups"]
        ]
        self.items += [
            {"key": item_key("poor", [p]), "kind": "poor", "paths": [p], "why": {p: ", ".join(w)}, "unsure": []}
            for p, w in data["poor"].items()
        ]
        self.poor: dict[str, list[str]] = data["poor"]
        self.live: dict[str, str] = data.get("live", {})
        self.times = {p: t for p, m in self.files.items() if "sharp" in m and (t := cull.when(p, m))}
        self.timeline = sorted((t, p) for p, t in self.times.items())
        self.signatures: dict[str, np.ndarray | None] = {}
        self.quarantine.mkdir(parents=True, exist_ok=True)
        self.log = self.quarantine / "log.json"
        self.batches: list[Batch] = json.loads(self.log.read_text("utf-8")) if self.log.exists() else []
        self.ids |= {digest(m["from"]): m["from"] for b in self.batches for m in b["moves"]}  # from earlier scans too
        self.lock = threading.Lock()
        self.database = Database(self.report)
        # what earlier reviews had not settled
        self.asked = {kind: {i["key"] for i in items} for kind, items in self.waiting().items()}

    def fingerprint(self, path: str) -> str | None:
        return self.files[path].get("fingerprint") or cull.fingerprint(path)

    def remember(self, batch: str, items: Iterable[Item], removed: Collection[str] = ()) -> None:
        """Record that everything in `items` was kept, except `removed` and what was already gone."""
        self.database.add_choices(
            [
                (batch, i["kind"], i["key"], p, fingerprint, p not in removed)
                for i in items
                for p in i["paths"]
                if os.path.exists(p) and (fingerprint := self.fingerprint(p))
            ]
        )

    def save(self) -> None:
        self.quarantine.mkdir(parents=True, exist_ok=True)  # the user may have deleted it to free up space
        cull.write_safely(self.log, json.dumps(self.batches, indent=1))

    def signature(self, path: str) -> np.ndarray | None:
        if path not in self.signatures:
            self.signatures[path] = signature(path)
        return self.signatures[path]

    def better(self, path: str) -> Better:
        """Up to two sharper photos of the same scene still in the library, most alike first: [(path, seconds apart)]."""
        taken = self.times.get(path)
        if taken is None:
            return []
        first = bisect.bisect_left(self.timeline, taken - NEAR, key=lambda x: x[0])
        last = bisect.bisect_right(self.timeline, taken + NEAR, key=lambda x: x[0])
        near = [
            (other, abs((other_taken - taken).total_seconds()))
            for other_taken, other in self.timeline[first:last]
            if other != path
            and other not in self.poor
            and os.path.exists(other)
            and self.files[other]["sharp"] > SHARPER * self.files[path]["sharp"]
        ]
        mine = self.signature(path) if near else None
        if mine is None:
            return []
        scored = [
            (alike(mine, theirs), other, gap) for other, gap in near if (theirs := self.signature(other)) is not None
        ]
        return [(other, gap) for score, other, gap in sorted(scored, reverse=True)[:2] if score >= ALIKE]

    def in_quarantine(self) -> list[Move]:
        """Logged moves whose file is still in quarantine, most recently removed first."""
        return [m for b in reversed(self.batches) for m in b["moves"] if os.path.exists(m["to"])]

    def quarantined(self) -> dict[str, str]:
        """{original path: where it is now}. A Live Photo's video is left out, because it follows its photo."""
        return {m["from"]: m["to"] for m in self.in_quarantine() if "with" not in m}

    def locate(self, path: str) -> str:
        """Where a file is now. Checks only this file's own moves: quarantined() looks at every file ever removed."""
        if os.path.exists(path):
            return path
        # oldest first, so a path that was quarantined twice gives the same file as quarantined()
        moved = (m["to"] for b in self.batches for m in b["moves"] if m["from"] == path and "with" not in m)
        return next((to for to in moved if os.path.exists(to)), path)

    def restore(self, paths: list[str]) -> Moved:
        """Put chosen files back. That counts as keeping them, so they are not suggested again."""
        with self.lock:
            now = self.quarantined()
            if not set(paths) <= set(now):
                raise ValueError("That page is out of date. Reload it.")
            videos = {m["with"]: (m["to"], m["from"]) for m in self.in_quarantine() if "with" in m}
            res = self.shift([(now[p], p) for p in paths] + [videos[p] for p in paths if p in videos])
            back = {now[p] for p in paths if not os.path.exists(now[p])}
            self.database.put_back([(b["id"], m["from"]) for b in self.batches for m in b["moves"] if m["to"] in back])
            return res

    def google_photos(self) -> google_photos.Prepared:
        if not self.folders:
            raise ValueError("The last scan was made by an older photo-cull. Scan again first.")
        with self.lock:  # nothing may be put back while this compares the quarantine with the library
            return google_photos.prepare([(m["from"], m["to"]) for m in self.in_quarantine()], self.folders)

    def waiting(self) -> dict[str, list[Waiting]]:
        """-> {kind: pending(kind)}"""
        kept = self.database.kept()
        return {kind: self.pending(kind, kept) for kind in TITLES}

    def pending(self, kind: str, kept: Kept | None = None) -> list[Waiting]:
        """Groups with something to decide: a file the user has not kept before, more copies of it than they kept, or
        files they kept in different groups and so never compared."""
        known = (self.database.kept() if kept is None else kept).get(kind, {})
        out: list[Waiting] = []
        for i in self.items:
            if i["kind"] == kind:
                alive = [p for p in i["paths"] if os.path.exists(p)]
                if len(alive) >= (1 if kind == "poor" else 2):
                    prints = {p: self.fingerprint(p) for p in alive}
                    copies = Counter(prints.values())
                    kept_in = {print_: known.get(print_ or "", {}) for print_ in copies}
                    before = [p for p in alive if copies[prints[p]] <= max(kept_in[prints[p]].values(), default=0)]
                    apart = any(a.keys().isdisjoint(b) for a, b in combinations(kept_in.values(), 2))
                    if apart or len(before) < len(alive):
                        out.append({**i, "paths": alive, "kept_before": before})
        return out

    def emptied_by(self, ticked: set[str]) -> list[Item]:
        """Groups that removing `ticked` would leave without any photo, whether or not they are on this page."""
        return [
            i
            for i in self.items
            if i["kind"] != "poor"
            and ticked & set(i["paths"])
            and not any(p not in ticked and os.path.exists(p) for p in i["paths"])
        ]

    def move(self, keys: list[str], ticked: Collection[str], remove_all: bool = False) -> Moved:
        """Quarantine `ticked` and mark the items in `keys` reviewed. Checks everything before moving anything."""
        with self.lock:
            items = [i for i in self.items if i["key"] in set(keys)]
            ticked = set(ticked)
            if not ticked <= {p for i in items for p in i["paths"]}:
                raise ValueError("That page is out of date. Reload it.")
            emptied = self.emptied_by(ticked)
            if emptied and not remove_all:
                names = [Path(i["paths"][0]).name for i in emptied]
                raise NothingLeft(
                    f"Nothing will be kept from {len(names)} group{'s' if len(names) > 1 else ''}:\n"
                    + "\n".join(names[:10])
                    + ("\n..." if len(names) > 10 else "")
                    + "\n\nRemove every photo in them?"
                )
            for p in ticked:
                if not os.path.exists(p) or os.path.getsize(p) != self.files[p]["bytes"]:
                    raise ValueError(f"{Path(p).name} changed since the scan. Run cull.py again.")
            stamp = datetime.now().strftime("%Y-%m-%d %H.%M.%S.%f")

            def dest(path: str) -> str:
                return str(self.quarantine / stamp / Path(path).relative_to(Path(path).anchor))

            moves: list[Move] = [{"from": p, "to": dest(p)} for p in sorted(ticked)]
            # the moving half of a Live Photo goes with its photo
            moves += [
                {"from": video, "to": dest(video), "with": p}
                for p in sorted(ticked)
                if (video := self.live.get(p)) and os.path.exists(video)
            ]
            self.batches.append({"id": stamp, "moves": moves})
            self.save()  # logged before moving, so a crash halfway can still be undone
            self.remember(stamp, items, ticked)
            return self.shift([(m["from"], m["to"]) for m in moves])

    def undo(self) -> Moved:
        """Put the latest batch back. It stays in the log if anything could not be restored."""
        with self.lock:
            if not self.batches:
                return {"moved": 0, "failed": []}
            b = self.batches[-1]
            # the others were never moved, or have been deleted from the quarantine since: nothing to restore
            res = self.shift([(m["to"], m["from"]) for m in b["moves"] if os.path.exists(m["to"])])
            if not res["failed"]:
                self.database.forget_choices(b["id"])
                self.batches.pop()
                self.save()
            return res

    @staticmethod
    def shift(pairs: Iterable[tuple[str, str]]) -> Moved:
        moved = 0
        failed: list[str] = []
        for src, dst in pairs:
            try:
                if os.path.exists(dst):
                    raise FileExistsError("a file is already there")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                try:
                    shutil.move(src, dst)
                except OSError:
                    # a file open in another program can be copied but not removed: drop our copy, keep the original
                    if os.path.exists(src) and os.path.exists(dst):
                        os.remove(dst)
                    raise
                moved += 1
            except OSError as e:
                failed.append(f"{Path(src).name}: {e}")
        return {"moved": moved, "failed": failed}

    def figure(self, path: str, label: str, ticked: bool = False, stays: bool = False) -> dict[str, Any]:
        """What the page shows for one file."""
        m = self.files.get(path) or {"bytes": os.path.getsize(self.locate(path))}  # quarantined in an earlier scan
        p = Path(path)
        size = f"{m['bytes'] / 1e6:.1f} MB"
        if "w" in m:
            size = f"{m['w']}×{m['h']}, {size}"
        if path in self.live:
            size = f"Live Photo, {size}"
        return {
            "id": digest(path),
            "path": path,
            "label": label,
            "ticked": ticked,
            "stays": stays,
            "size": size,
            "name": p.name,
            "place": f"{p.parent.name}/{p.name}",
            "info": f"{label} | {p.name} | {size}",
            "video": ext(p) in cull.VIDEO,
            "thumb": cull.thumb_path(path, self.report).exists(),
        }

    def quarantine_page(self, removed: list[str], n: int) -> dict[str, Any]:
        pages = max(1, math.ceil(len(removed) / SKIM))
        n = min(max(n, 1), pages)
        reasons = {p: why for i in self.items for p, why in i["why"].items()}
        groups = [
            {"key": "", "figures": [self.figure(p, reasons.get(p, "removed"))]}
            for p in removed[(n - 1) * SKIM : n * SKIM]
        ]
        space = readable_size(sum(os.path.getsize(m["to"]) for m in self.in_quarantine()))
        return {"groups": groups, "page_no": n, "pages": pages, "last_page": False, "undo": None, "space": space}

    def better_shots(self, paths: Iterable[str]) -> dict[str, Better]:
        """-> {photo: better(photo)}, with thumbnails made for the shots found. Videos are left out."""
        photos = [p for p in paths if ext(p) in cull.PHOTO]
        with ThreadPoolExecutor(8) as ex:
            better = dict(zip(photos, ex.map(self.better, photos), strict=True))
            list(ex.map(lambda p: cull.thumb(p, self.report), {p for shots in better.values() for p, _ in shots}))
        return better

    def review_page(self, kind: str, waiting: list[Waiting]) -> dict[str, Any]:
        todo = waiting[:PAGE]
        better = self.better_shots([i["paths"][0] for i in todo]) if kind == "poor" else {}
        groups = []
        for i in todo:
            figures = []
            for p in i["paths"]:
                why = i["why"].get(p)
                # poor, but there is no better shot to keep instead. Videos are never compared, so they count too
                only_one = kind == "poor" and not better.get(p)
                ticked = bool(why) and p not in i["unsure"] and p not in i["kept_before"] and not only_one
                if why and p in better:
                    why += " | no better shot found" if only_one else " | better shot found"
                if why and p in i["kept_before"]:
                    why += " | you kept it before"
                figures.append(self.figure(p, why or "suggested keeper", ticked))
                figures += [
                    self.figure(other, f"stays: sharper, {gap:.0f}s apart", stays=True)
                    for other, gap in better.get(p, [])
                ]
            groups.append({"key": i["key"], "figures": figures})
        # an undo brings back what an earlier review settled
        total, left = len(self.asked[kind] | {i["key"] for i in waiting}), len(waiting)
        page_no = math.ceil((total - left) / PAGE) + 1
        last = self.batches[-1]["moves"] if self.batches else None
        return {
            "groups": groups,
            "settled": sum(i["kind"] == kind for i in self.items) - total,
            "total": total,
            "left": left,
            "page_no": page_no,
            "pages": page_no - 1 + math.ceil(left / PAGE),
            "last_page": left <= PAGE,
            "undo": None if last is None else sum(os.path.exists(m["to"]) for m in last),
        }

    def page(self, kind: str | None, token: str, n: int = 1) -> str:
        """`kind` is a tab, or None for the first one with something to review."""
        waiting = self.waiting()
        kind = kind or next((k for k in TITLES if waiting[k]), "quarantine")
        removed = list(self.quarantined())
        tabs = [{"kind": k, "title": title, "count": len(waiting[k])} for k, title in TITLES.items()]
        tabs.append({"kind": "quarantine", "title": "Quarantine", "count": len(removed)})
        if kind == "quarantine":
            data = self.quarantine_page(removed, n)
        else:
            data = self.review_page(kind, waiting[kind])
        return TEMPLATES.get_template("review.html").render(
            kind=kind,
            token=token,
            tabs=tabs,
            folder=str(self.quarantine),
            sync_note=self.sync_note,
            version=VERSION,
            **data,
        )


def adopt_log(report: AnyPath, quarantine: AnyPath) -> None:
    """Up to 0.6.0 the log recorded which groups were reviewed, as ids that only match the report they were made from.
    Move those of the current report to the database."""
    log = Path(quarantine) / "log.json"
    if not log.exists() or not any(b.get("reviewed") for b in json.loads(log.read_text("utf-8"))):
        return
    review = Review(report, quarantine)
    for b in review.batches:
        reviewed = set(b.get("reviewed", []))
        items = [i for i in review.items if i["key"] in reviewed]
        if items:
            review.remember(b["id"], items)
            b["reviewed"] = sorted(reviewed - {i["key"] for i in items})
    review.save()


def serve(review: Review, port: int) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        server: ThreadingHTTPServer  # ty: ignore[incompatible-mutable-override]  # the only kind that uses this

        def reply(
            self,
            code: int,
            body: Mapping[str, Any] | str | bytes,
            ctype: str = "application/json",
            cache: str = "no-store",
            headers: dict[str, str] | None = None,
        ) -> None:
            if isinstance(body, Mapping):
                body = json.dumps(body)
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            for name, value in {
                "Content-Type": ctype,
                "Content-Length": str(len(body)),
                "Cache-Control": cache,
                "Content-Security-Policy": CSP,
                "Cross-Origin-Resource-Policy": "same-origin",
                "X-Frame-Options": "DENY",
                **(headers or {}),
            }.items():
                self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass  # the browser moved on to another picture

        def media(self, path: str) -> None:
            """Read into memory and close before sending: a file held open could not be moved."""
            if ext(path) in cull.HEIC:  # browsers can't show it
                out = io.BytesIO()
                with Image.open(path) as im:
                    im.convert("RGB").save(out, "JPEG", quality=90, icc_profile=im.info.get("icc_profile"))
                return self.reply(200, out.getvalue(), "image/jpeg", cache=MEDIA_CACHE)
            size, ctype = os.path.getsize(path), mimetypes.guess_type(path)[0] or "application/octet-stream"
            if not ctype.startswith("video/"):
                return self.reply(200, Path(path).read_bytes(), ctype, cache=MEDIA_CACHE)
            m = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", "bytes=0-"))
            start = int(m[1]) if m else 0
            if start >= size:
                return self.reply(416, b"", ctype, headers={"Content-Range": f"bytes */{size}"})
            end = min(size, start + CHUNK, int(m[2]) + 1 if m and m[2] else size)
            with open(path, "rb") as f:
                f.seek(start)
                body = f.read(end - start)
            served = f"bytes {start}-{start + len(body) - 1}/{size}"
            self.reply(206, body, ctype, headers={"Accept-Ranges": "bytes", "Content-Range": served})

        def local(self) -> bool:  # stops other websites reaching this server through DNS tricks
            ok = self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
            if not ok:
                self.reply(403, {"error": "forbidden"})
            return ok

        def do_GET(self) -> None:
            if not self.local():
                return
            path, _, query = self.path.partition("?")
            if path == "/":
                args = {k: v[0] for k, v in parse_qs(query).items()}
                kind, n = args.get("s"), args.get("n", "")
                if kind not in [*TITLES, "quarantine"]:
                    kind = None
                page = review.page(kind, token, int(n) if n.isdecimal() else 1)
                return self.reply(200, page, "text/html; charset=utf-8")
            if path in ASSETS:
                file, ctype = ASSETS[path]
                return self.reply(200, file.read_bytes(), ctype)
            folder, _, name = path.removeprefix("/").partition("/")
            original = review.ids.get(name.removesuffix(".jpg"))  # only files in the report or the log are served
            try:
                if original and folder == "full":
                    return self.media(review.locate(original))
                if original and folder == "thumbs":
                    return self.reply(200, cull.thumb_path(original, review.report).read_bytes(), "image/jpeg")
            except OSError:
                return self.reply(404, {"error": "file is gone"})
            self.reply(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self.local():
                return
            if not secrets.compare_digest(self.headers.get("X-Token", ""), token):
                return self.reply(403, {"error": "This page is from an earlier session. Reload it."})
            try:
                b = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if self.path == "/move":
                    return self.reply(200, review.move(b["keys"], b["ticked"], b.get("remove_all") is True))
                if self.path == "/undo":
                    return self.reply(200, review.undo())
                if self.path == "/restore":
                    return self.reply(200, review.restore(b["ticked"]))
                if self.path == "/google-photos":
                    return self.reply(200, review.google_photos())
                if self.path == "/open-quarantine":
                    # deleting is left to the user: Windows can skip its Recycle Bin without saying so
                    review.quarantine.mkdir(parents=True, exist_ok=True)
                    open_file(str(review.quarantine))
                    return self.reply(200, {})
                if self.path == "/open" and digest(b["path"]) in review.ids:
                    open_file(review.locate(b["path"]))
                    return self.reply(200, {})
                self.reply(404, {"error": "not found"})
            except NothingLeft as e:
                self.reply(409, {"error": str(e), "confirm": True})
            except (ValueError, KeyError, OSError, sqlite3.Error) as e:
                self.reply(400, {"error": str(e)})

        def log_message(self, format: str, *args: Any) -> None:
            pass

    class Server(ThreadingHTTPServer):
        # On Windows this would let a second copy share the port, and the two would overwrite each other's log.
        # Elsewhere it doesn't, and without it the port stays blocked for a minute after a review is closed.
        allow_reuse_address = sys.platform != "win32"

    return Server(("127.0.0.1", port), Handler)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", type=Path)
    ap.add_argument("-q", "--quarantine", required=True, type=Path)
    ap.add_argument("-p", "--port", type=int, default=PORT)
    a = ap.parse_args(argv)
    adopt_log(a.report, a.quarantine)
    try:
        server = serve(Review(a.report, a.quarantine), a.port)
    except OSError as e:
        sys.exit(f"Could not start on port {a.port}. Is a review window already open? ({e})")
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Reviewing at {url}  (Ctrl+C to stop)", flush=True)
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit()


if __name__ == "__main__":
    main()
