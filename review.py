"""Review cull.py's suggestions in the browser and move the ticked files to a quarantine folder.

    python review.py REPORTDIR -q QUARANTINEDIR

Files are only ever moved, never deleted. QUARANTINEDIR/log.json records every move, and Undo reverses them.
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
import sys
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import numpy as np
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from PIL import Image, ImageOps

import cull

PAGE = 40  # groups (or single files) per page
PORT = 8765
SKIM = 100  # files per page in the quarantine tab
# A "better shot" of a poor photo was taken this close to it, looks this alike (0-1) and is this much sharper.
# Measured on 11k photos: 79% of shots within 3s score above 0.65, and 1% of unrelated ones.
NEAR, ALIKE, SHARPER = timedelta(seconds=60), 0.65, 1.5
TITLES = {"exact": "Exact duplicates", "similar": "Similar shots", "poor": "Poor quality"}
CHUNK = 4 << 20  # video is served in pieces this big

WEB = Path(__file__).parent / "web"
ASSETS = {"/web/review.css": "text/css; charset=utf-8", "/web/review.js": "text/javascript; charset=utf-8"}
CSP = "default-src 'self'; frame-ancestors 'none'"  # nothing inline and nothing from other sites can run
TEMPLATES = Environment(
    loader=FileSystemLoader(WEB), autoescape=True, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True
)


def digest(path):
    return hashlib.sha1(path.encode()).hexdigest()[:16]  # same as the thumbnail names from cull.py


def signature(path):
    """The photo shrunk to 20x20 colours, where blur no longer matters. None if unreadable."""
    try:
        with Image.open(path) as im:
            im.draft("RGB", (128, 128))
            im = ImageOps.exif_transpose(im).convert("RGB").resize((20, 20), Image.Resampling.BOX)
            return np.asarray(im, dtype=np.float32)
    except Exception:  # any decode failure means it can't be compared
        return None


def alike(a, b, shift=3):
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


class NothingLeft(ValueError):
    """The move would leave no copy of some photos, so the user has to confirm it."""


class Review:
    def __init__(self, report, quarantine):
        self.report, self.q = Path(report).resolve(), Path(quarantine).resolve()
        data = json.loads((self.report / "report.json").read_text("utf-8"))
        self.files = data["files"]
        self.ids = {digest(p): p for p in self.files}
        if any(self.q.is_relative_to(d) for d in {Path(p).parent for p in self.files}):
            raise SystemExit("The quarantine folder must be outside the scanned folders")
        self.items = [
            {
                "kind": g["kind"],
                "paths": [g["keep"]] + [r["path"] for r in g["rejects"]],
                "why": {r["path"]: r["why"] for r in g["rejects"]},
                "unsure": [r["path"] for r in g["rejects"] if r.get("unsure")],
            }
            for g in data["groups"]
        ]
        self.items += [{"kind": "poor", "paths": [p], "why": {p: ", ".join(w)}} for p, w in data["poor"].items()]
        for i in self.items:
            i["key"] = hashlib.sha1("\n".join([i["kind"], *i["paths"]]).encode()).hexdigest()
        self.poor, self.live = data["poor"], data.get("live", {})
        self.times = {p: t for p, m in self.files.items() if "sharp" in m and (t := cull.when(p, m))}
        self.timeline = sorted((t, p) for p, t in self.times.items())
        self.signatures = {}
        self.q.mkdir(parents=True, exist_ok=True)
        self.log = self.q / "log.json"
        self.batches = json.loads(self.log.read_text("utf-8")) if self.log.exists() else []
        self.ids |= {digest(m["from"]): m["from"] for b in self.batches for m in b["moves"]}  # from earlier scans too
        self.lock = threading.Lock()

    def save(self):
        tmp = self.log.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.batches, indent=1), "utf-8")
        os.replace(tmp, self.log)

    def signature(self, path, at=None):
        if path not in self.signatures:
            self.signatures[path] = signature(at or path)
        return self.signatures[path]

    def better(self, path, at=None):
        """Up to two sharper photos of the same scene still in the library, most alike first: [(path, seconds apart)].
        `at` is where the file is now, if it has been moved."""
        t = self.times.get(path)
        if t is None:
            return []
        lo, hi = (
            bisect.bisect_left(self.timeline, t - NEAR, key=lambda x: x[0]),
            bisect.bisect_right(self.timeline, t + NEAR, key=lambda x: x[0]),
        )
        near = [
            (q, u)
            for u, q in self.timeline[lo:hi]
            if q != path
            and q not in self.poor
            and os.path.exists(q)
            and self.files[q]["sharp"] > SHARPER * self.files[path]["sharp"]
        ]
        mine = self.signature(path, at) if near else None
        if mine is None:
            return []
        scored = [
            (alike(mine, s), q, abs((u - t).total_seconds())) for q, u in near if (s := self.signature(q)) is not None
        ]
        return [(q, gap) for score, q, gap in sorted(scored, reverse=True)[:2] if score >= ALIKE]

    def quarantined(self, halves=False):
        """{original path: where it is now}, most recently removed first.
        `halves` gives the Live Photo videos instead, as {photo: (original path, where it is now)}."""
        there = [m for b in reversed(self.batches) for m in b["moves"] if os.path.exists(m["to"])]
        if halves:
            return {m["with"]: (m["from"], m["to"]) for m in there if "with" in m}
        return {m["from"]: m["to"] for m in there if "with" not in m}

    def locate(self, path):
        return path if os.path.exists(path) else self.quarantined().get(path, path)

    def restore(self, paths):
        """Put chosen files back. They stay marked as reviewed, so they are not suggested again."""
        with self.lock:
            now = self.quarantined()
            if not set(paths) <= set(now):
                raise ValueError("That page is out of date. Reload it.")
            halves = self.quarantined(halves=True)
            return self.shift([(now[p], p) for p in paths] + [halves[p][::-1] for p in paths if p in halves])

    def pending(self, kind):
        done = {k for b in self.batches for k in b["reviewed"]}
        out = []
        for i in self.items:
            if i["kind"] == kind and i["key"] not in done:
                alive = [p for p in i["paths"] if os.path.exists(p)]
                if len(alive) >= (1 if kind == "poor" else 2):
                    out.append({**i, "paths": alive})
        return out

    def move(self, keys, ticked, remove_all=False):
        """Quarantine `ticked` and mark the items in `keys` reviewed. Checks everything before moving anything."""
        with self.lock:
            items = [i for i in self.items if i["key"] in set(keys)]
            ticked = set(ticked)
            if not ticked <= {p for i in items for p in i["paths"]}:
                raise ValueError("That page is out of date. Reload it.")
            # checks every group the files belong to, on this page or not
            emptied = [
                i
                for i in self.items
                if i["kind"] != "poor"
                and ticked & set(i["paths"])
                and not any(p not in ticked and os.path.exists(p) for p in i["paths"])
            ]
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
            moves = [
                {"from": p, "to": str(self.q / stamp / Path(p).relative_to(Path(p).anchor))} for p in sorted(ticked)
            ]
            # the moving half of a Live Photo goes with its photo
            moves += [
                {"from": v, "to": str(self.q / stamp / Path(v).relative_to(Path(v).anchor)), "with": p}
                for p in sorted(ticked)
                if (v := self.live.get(p)) and os.path.exists(v)
            ]
            batch = {"id": stamp, "reviewed": list(keys), "moves": moves}
            self.batches.append(batch)
            self.save()  # logged before moving, so a crash halfway can still be undone
            return self.shift([(m["from"], m["to"]) for m in moves])

    def undo(self):
        """Put the latest batch back. It stays in the log if anything could not be restored."""
        with self.lock:
            if not self.batches:
                return {"moved": 0, "failed": []}
            b = self.batches[-1]
            # files still at their original place were never moved, so there is nothing to restore
            res = self.shift(
                [(m["to"], m["from"]) for m in b["moves"] if os.path.exists(m["to"]) or not os.path.exists(m["from"])]
            )
            if not res["failed"]:
                self.batches.pop()
                self.save()
            return res

    @staticmethod
    def shift(pairs):
        moved, failed = 0, []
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

    def figure(self, path, label, ticked=False, stays=False):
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
            "place": f"{p.parent.name}/{p.name}",
            "info": f"{label} | {p.name} | {size}",
            "video": p.suffix.lower() in cull.VIDEO,
            "thumb": (self.report / "thumbs" / f"{digest(path)}.jpg").exists(),
        }

    def quarantine_page(self, n):
        now = list(self.quarantined())
        pages = max(1, math.ceil(len(now) / SKIM))
        n = min(max(n, 0), pages - 1)
        reasons = {p: why for i in self.items for p, why in i["why"].items()}
        groups = [
            {"key": "", "figures": [self.figure(p, reasons.get(p, "removed"))]} for p in now[n * SKIM : (n + 1) * SKIM]
        ]
        return {"groups": groups, "page_no": n + 1, "pages": pages, "last_page": False, "undo": None}

    def review_page(self, kind):
        waiting = self.pending(kind)
        todo = waiting[:PAGE]
        better = {}
        if kind == "poor":
            photos = [i["paths"][0] for i in todo if Path(i["paths"][0]).suffix.lower() in cull.PHOTO]
            with ThreadPoolExecutor(8) as ex:
                better = dict(zip(photos, ex.map(self.better, photos), strict=False))
                list(ex.map(lambda p: cull.thumb(p, self.report), {p for shots in better.values() for p, _ in shots}))
        groups = []
        for i in todo:
            figures = []
            for p in i["paths"]:
                why = i["why"].get(p)
                ticked = bool(why) and p not in i.get("unsure", []) and better.get(p) != []
                if p in better:
                    why += " | better shot found" if better[p] else " | no better shot found"
                figures.append(self.figure(p, why or "suggested keeper", ticked))
                figures += [
                    self.figure(q, f"stays: sharper, {gap:.0f}s apart", stays=True) for q, gap in better.get(p, [])
                ]
            groups.append({"key": i["key"], "figures": figures})
        total, left = sum(i["kind"] == kind for i in self.items), len(waiting)
        page_no = math.ceil((total - left) / PAGE) + 1
        last = self.batches[-1]["moves"] if self.batches else None
        return {
            "groups": groups,
            "total": total,
            "left": left,
            "page_no": page_no,
            "pages": page_no - 1 + math.ceil(left / PAGE),
            "last_page": left <= PAGE,
            "undo": None if last is None else sum(os.path.exists(m["to"]) for m in last),
        }

    def page(self, kind, token, n=0):
        tabs = [{"kind": k, "title": title, "count": len(self.pending(k))} for k, title in TITLES.items()]
        tabs.append({"kind": "quarantine", "title": "Quarantine", "count": len(self.quarantined())})
        data = self.quarantine_page(n) if kind == "quarantine" else self.review_page(kind)
        return TEMPLATES.get_template("review.html").render(
            kind=kind, token=token, tabs=tabs, folder=str(self.q), version=cull.VERSION, **data
        )


def serve(review, port):
    token = secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body, ctype="application/json", **headers):
            body = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", headers.pop("cache", "no-store"))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            for k, v in headers.items():
                self.send_header(k.replace("_", "-"), v)
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass  # the browser moved on to another picture

        def media(self, path):
            """Read into memory and close before sending: a file held open could not be moved."""
            if Path(path).suffix.lower() in cull.HEIC:  # browsers can't show it
                out = io.BytesIO()
                with Image.open(path) as im:
                    im.convert("RGB").save(out, "JPEG", quality=90, icc_profile=im.info.get("icc_profile"))
                return self.reply(200, out.getvalue(), "image/jpeg", cache="private, max-age=600")
            size, ctype = os.path.getsize(path), mimetypes.guess_type(path)[0] or "application/octet-stream"
            if not ctype.startswith("video/"):
                return self.reply(200, Path(path).read_bytes(), ctype, cache="private, max-age=600")
            m = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", "bytes=0-"))
            start = int(m[1]) if m else 0
            if start >= size:
                return self.reply(416, b"", ctype, Content_Range=f"bytes */{size}")
            end = min(size, start + CHUNK, int(m[2]) + 1 if m and m[2] else size)
            with open(path, "rb") as f:
                f.seek(start)
                body = f.read(end - start)
            self.reply(
                206, body, ctype, Accept_Ranges="bytes", Content_Range=f"bytes {start}-{start + len(body) - 1}/{size}"
            )

        def local(self):  # stops other websites reaching this server through DNS tricks
            ok = self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
            if not ok:
                self.reply(403, {"error": "forbidden"})
            return ok

        def do_GET(self):
            if not self.local():
                return
            path, _, query = self.path.partition("?")
            if path == "/":
                args = {k: v[0] for k, v in parse_qs(query).items()}
                kind, n = args.get("s"), args.get("n", "0")
                if kind not in [*TITLES, "quarantine"]:
                    kind = next((k for k in TITLES if review.pending(k)), "quarantine")
                return self.reply(
                    200, review.page(kind, token, int(n) if n.isdecimal() else 0), "text/html; charset=utf-8"
                )
            if path in ASSETS:
                return self.reply(200, (WEB / Path(path).name).read_bytes(), ASSETS[path])
            full = review.ids.get(path.removeprefix("/full/"))
            if full and path.startswith("/full/"):
                try:
                    return self.media(review.locate(full))
                except OSError:
                    return self.reply(404, {"error": "file is gone"})
            f = review.report / "thumbs" / path.rsplit("/", 1)[-1]
            if (
                path.startswith("/thumbs/")
                and f.parent == review.report / "thumbs"
                and f.suffix == ".jpg"
                and f.is_file()
            ):
                return self.reply(200, f.read_bytes(), "image/jpeg")
            self.reply(404, {"error": "not found"})

        def do_POST(self):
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
                if self.path == "/open" and digest(b["path"]) in review.ids:
                    os.startfile(review.locate(b["path"]))
                    return self.reply(200, {})
                self.reply(404, {"error": "not found"})
            except NothingLeft as e:
                self.reply(409, {"error": str(e), "confirm": True})
            except (ValueError, KeyError, OSError) as e:
                self.reply(400, {"error": str(e)})

        def log_message(self, *a):
            pass

    class Server(ThreadingHTTPServer):
        # Windows would otherwise let a second copy share the port, and the two would overwrite each other's log
        allow_reuse_address = False

    return Server(("127.0.0.1", port), Handler)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", type=Path)
    ap.add_argument("-q", "--quarantine", required=True, type=Path)
    ap.add_argument("-p", "--port", type=int, default=PORT)
    a = ap.parse_args(argv)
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
