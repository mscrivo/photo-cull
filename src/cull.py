"""Find duplicate, near-duplicate and poor-quality photos/videos. READ-ONLY on the scanned folders.

    python src/cull.py DIR [DIR ...] -o OUTDIR

Writes OUTDIR/report.json, thumbs/ and cache.json, for review.py to show. Never moves or deletes media.
Needs: pillow, pillow-heif, numpy, ffmpeg/ffprobe, czkawka CLI. The launchers and installers provide them.
"""

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, NotRequired, TypedDict, TypeVar

import numpy as np
from PIL import ExifTags, Image, ImageOps
from pillow_heif import register_heif_opener

# organize.py and review.py rely on these two as well
register_heif_opener()  # to open HEIC photos
Image.MAX_IMAGE_PIXELS = 250_000_000  # Pillow refuses twice this. Its own limit is too low for 200-megapixel phones

HEIC = {".heic", ".heif"}
PHOTO = {".jpg", ".jpeg", ".png", ".gif", ".webp"} | HEIC
VIDEO = {".mp4", ".mov"}
MEDIA = PHOTO | VIDEO

# Tuning knobs: every camera and photographer differs, so expect to adjust these.
BLUR_CUTOFF = 60.0  # photo sharpness below this is flagged; raise to flag more
VIDEO_BLUR_CUTOFF = 8.0  # ffmpeg blurdetect above this is flagged; lower to flag more
SHORT_SECONDS = 2.0
DARK_P95 = 40  # a photo is very dark if even its bright parts (95th percentile, 0-255) are below this
BRIGHT_P5 = 235  # and blown out if even its dark parts (5th percentile) are above this
BLACK_SHARE = 0.8  # a video is mostly black if this share of its frames is
FROZEN_MOTION = 0.3  # a video is frozen if its frames differ by less than this
LIVE_SECONDS = 5  # a .mov this short, named like the photo next to it, is the moving half of a Live Photo
CZKAWKA_PIXELS = 100_000_000  # czkawka runs out of memory on photos not far above this, so it gets a preview instead
SIMILARITY = 30  # czkawka max difference, 0-40; lower for stricter matches

CACHE_VERSION = 1  # bump when the metrics below change
SAVE_SECONDS = 20  # how often a scan saves what it measured, for when its window is closed halfway
BLACK_LUMA = 24  # average brightness of a black video frame; part of the cached metrics

FINGERPRINT_ENDS = 64 << 10  # how much of each end of a file its fingerprint reads

GAPS = {60: "within a minute", 3600: "within an hour", 86400: "within a day", math.inf: "over a day apart"}

T = TypeVar("T")
AnyPath = str | os.PathLike[str]


class Metrics(TypedDict, total=False):
    """What was measured of a file: only `error`, or else the size and what its kind of file has."""

    error: str
    w: int
    h: int
    taken: str | None
    # photos
    sharp: float
    p5: float
    p95: float
    # videos
    duration: float
    black: float
    motion: float | None
    blur: float | None


class FileInfo(Metrics, total=False):
    """What the report says of a file."""

    bytes: int
    capture_time: str | None
    fingerprint: str | None  # only of files the review shows


class Reject(TypedDict):
    path: str
    why: str
    unsure: NotRequired[bool]  # the user should decide


class Group(TypedDict):
    kind: str  # exact or similar
    keep: str
    rejects: list[Reject]


def ext(path: AnyPath) -> str:
    return Path(path).suffix.lower()


def media_in(folder: Path) -> Iterator[Path]:
    return (p for p in folder.rglob("*") if ext(p) in MEDIA and p.is_file())


def in_apple_photos(path: AnyPath) -> bool:
    """Whether this is an Apple Photos library or inside one. Moving files out of it would damage it."""
    return any(ext(part) == ".photoslibrary" for part in Path(path).parts)


def digest(path: str) -> str:
    """Short id for a path, used in thumbnail names and the review page's links."""
    return hashlib.sha1(path.encode()).hexdigest()[:16]


def fingerprint(path: AnyPath) -> str | None:
    """Short id for a file's contents, which stays the same when it is moved or renamed. None if it can't be read.
    Reads only both ends, because videos are big. With the size, that is enough to tell photos and videos apart."""
    try:
        with open(path, "rb") as f:
            head = f.read(FINGERPRINT_ENDS)
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - FINGERPRINT_ENDS))
            return hashlib.sha1(b"%d|" % size + head + f.read()).hexdigest()
    except OSError:
        return None


def write_safely(path: Path, text: str) -> None:
    """Replace a file in one step, so that stopping halfway never leaves half a file."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, "utf-8")
    os.replace(tmp, path)


def thumb_path(path: str, outdir: Path) -> Path:
    return outdir / "thumbs" / f"{digest(path)}.jpg"


def members(group: Group) -> list[str]:
    """Every path in a report group, the keeper first."""
    return [group["keep"], *(r["path"] for r in group["rejects"])]


def exif_taken(im: Image.Image) -> str | None:
    """Capture date as EXIF writes it, like "2024:05:06 07:08:09", or None."""
    taken = im.getexif().get_ifd(ExifTags.IFD.Exif).get(ExifTags.Base.DateTimeOriginal)
    return str(taken).strip("\0 ") if taken else None


def sharpness(gray: np.ndarray) -> float:
    """Detail in the sharpest tenth of the frame, so a soft background alone isn't 'blurry'.
    Takes the weaker of the two directions, because motion blur only smears one of them."""
    h, w = gray.shape
    if h < 16 or w < 16:
        return 0.0
    dx = gray[1:-1, 2:] - 2 * gray[1:-1, 1:-1] + gray[1:-1, :-2]
    dy = gray[2:, 1:-1] - 2 * gray[1:-1, 1:-1] + gray[:-2, 1:-1]
    tiles = [
        min(float(tx.var()), float(ty.var()))
        for rx, ry in zip(np.array_split(dx, 8), np.array_split(dy, 8), strict=True)
        for tx, ty in zip(np.array_split(rx, 8, axis=1), np.array_split(ry, 8, axis=1), strict=True)
    ]
    return float(np.percentile(tiles, 90))


def load_gray(im: Image.Image) -> Image.Image:
    im.draft("L", (1024, 1024))
    im = im.convert("L")
    im.thumbnail((1024, 1024), Image.Resampling.BOX)
    return im


def analyze_photo(path: AnyPath) -> Metrics:
    try:
        with Image.open(path) as im:
            w, h = im.size
            taken = exif_taken(im)
            gray = np.asarray(load_gray(im), dtype=np.float32)
    except Exception as e:  # any decode failure means the same thing here
        return {"error": f"{type(e).__name__}: {e}"}
    p5, p95 = np.percentile(gray, [5, 95])
    return {
        "w": w,
        "h": h,
        "taken": taken,
        "sharp": round(sharpness(gray), 2),
        "p5": float(p5),
        "p95": float(p95),
    }


def run(cmd: list[str], stderr: int | None = subprocess.PIPE) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=stderr, text=True, encoding="utf-8", errors="replace")


def step(n: int, what: str) -> None:
    print(f"Step {n} of 5: {what}", flush=True)


def progress(what: str, results: Iterable[T], total: int) -> Iterator[T]:
    """Pass `results` on as they come in, with one line on screen that counts them."""
    start = shown = time.monotonic()
    live = sys.stdout.isatty()

    def show(text: str, end: str = "") -> None:  # padded, to cover what the line said before
        print(f"\r  {f'{what}: {text}':<60}" if live else f"  {what}: {text}", end=end, flush=True)

    if live and total:
        show(f"0 of {total}")
    for n, result in enumerate(results, 1):
        yield result
        now = time.monotonic()
        if live and now - shown > 0.2:
            shown, left = now, (now - start) / n * (total - n)
            about = f", about {max(1, round(left / 60))} min left" if now - start > 5 else ""
            show(f"{n} of {total}{about}")
    if total:
        show(f"{total} done", "\n")


def analyze_video(path: str) -> Metrics:
    entries = "stream=width,height:format=duration:format_tags=creation_time"
    p = run([*f"ffprobe -v error -select_streams v:0 -show_entries {entries} -of json".split(), path])
    try:
        info = json.loads(p.stdout)
        out: Metrics = {
            "w": info["streams"][0]["width"],
            "h": info["streams"][0]["height"],
            "duration": float(info["format"]["duration"]),
            "taken": info["format"].get("tags", {}).get("creation_time"),
        }
    except (ValueError, KeyError, IndexError):
        return {"error": p.stderr.strip()[:200] or "no readable video stream"}
    # ponytail: keyframes only (~1/s on phones), so damage between keyframes is missed; decode all if it matters
    filters = "scale=480:-2,format=yuv420p,signalstats,blurdetect,metadata=print:file=-"
    p = run(
        [
            *"ffmpeg -v error -threads 2 -skip_frame nokey -i".split(),
            path,
            *f"-an -vf {filters} -fps_mode passthrough -f null -".split(),
        ]
    )

    def values(key: str) -> list[float]:
        return [float(v) for v in re.findall(rf"^lavfi\.{key}=(-?[\d.]+)", p.stdout, re.M)]

    luma, diff, blur = values(r"signalstats\.YAVG"), values(r"signalstats\.YDIF")[1:], values("blur")
    if not luma:
        return {"error": p.stderr.strip()[:200] or "no decodable frames"}
    out["black"] = sum(v < BLACK_LUMA for v in luma) / len(luma)
    out["motion"] = statistics.median(diff) if len(diff) >= 2 else None
    out["blur"] = round(statistics.median(blur), 2) if blur else None
    return out


def problems(m: Metrics) -> list[str]:
    """Reasons a file looks poor. Empty means fine."""
    if "error" in m:
        return ["damaged or unreadable"]
    out = []
    if "duration" in m:
        if m["duration"] < SHORT_SECONDS:
            out.append(f"very short ({m['duration']:.1f}s)")
        if m["black"] >= BLACK_SHARE:
            out.append("mostly black")
        else:
            if m["motion"] is not None and m["motion"] < FROZEN_MOTION:
                out.append("frozen picture")
            if m["blur"] is not None and m["blur"] > VIDEO_BLUR_CUTOFF:
                out.append("blurry")
        return out
    if m["p95"] < DARK_P95:
        out.append("very dark")
    elif m["p5"] > BRIGHT_P5:
        out.append("blown out")
    elif m["sharp"] < BLUR_CUTOFF:
        out.append("blurry")
    return out


def live_pairs(paths: Collection[str], metrics: Mapping[str, Metrics]) -> dict[str, str]:
    """-> {photo: its Live Photo video}. The two halves are judged, moved and restored as one."""

    def stem(path: str) -> str:
        return os.path.normcase(os.path.splitext(path)[0])

    photos = {stem(p): p for p in paths if ext(p) in PHOTO}
    return {
        photos[stem(p)]: p
        for p in paths
        if ext(p) == ".mov" and metrics[p].get("duration", math.inf) <= LIVE_SECONDS and stem(p) in photos
    }


def preview(path: str, folder: Path) -> str | None:
    """Small JPEG stand-in for a photo that the czkawka CLI can't read: HEIC, or very large. -> its path, or None if unreadable."""
    s = os.stat(path)
    dest = folder / (hashlib.sha1(f"{path}|{s.st_size}|{s.st_mtime_ns}".encode()).hexdigest() + ".jpg")
    if not dest.exists():
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((512, 512))
                im.save(dest, quality=90)
        except Exception:  # analyze_photo reports it as damaged
            return None
    return str(dest)


def czkawka(
    kind: str, dirs: Iterable[Path], files: Iterable[str], *extra: str, aliases: dict[str, str] | None = None
) -> list[list[str]]:
    """-> groups of paths, spelled as in `files` (czkawka lowercases parts of Windows paths).
    `aliases` maps stand-in files to the real ones."""
    real = {os.path.normcase(p): p for p in files} | {os.path.normcase(k): v for k, v in (aliases or {}).items()}
    exe = shutil.which("czkawka_cli") or shutil.which("windows_czkawka_cli")
    if not exe:
        fix = "winget install qarmin.czkawka.cli" if sys.platform == "win32" else "run photo-cull's install.sh again"
        sys.exit(f"czkawka CLI not found: {fix}")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.json"
        cmd = [exe, kind]
        for d in dirs:
            cmd += ["-d", str(d)]
        cmd += ["-E", "*.photoslibrary*"]  # only to save time: `files` has nothing from there
        # on a terminal, czkawka shows its own progress there and clears it when done
        stderr = None if sys.stderr.isatty() else subprocess.PIPE
        p = run(cmd + ["-m", "1", "-N", "-W", "-C", str(out), *extra], stderr)
        if p.returncode:
            sys.exit(f"czkawka {kind} failed ({p.returncode}):\n{p.stdout[-1000:]}{(p.stderr or '')[-1000:]}")
        data = json.loads(out.read_text("utf-8")) if out.exists() else []
    groups: list[list[str]] = []

    def walk(node: Any) -> None:  # each mode nests its groups differently; a group is always a list of {path: ...}
        if isinstance(node, list) and node and all(isinstance(x, dict) and "path" in x for x in node):
            found = (real[k] for x in node if (k := os.path.normcase(os.path.normpath(x["path"]))) in real)
            groups.append(list(dict.fromkeys(found)))  # once each, also if czkawka read a photo and its stand-in
        elif isinstance(node, (list, dict)):
            for x in node.values() if isinstance(node, dict) else node:
                walk(x)

    walk(data)
    return groups


def capture_time(path: str, m: Metrics) -> str | None:
    if m.get("taken"):
        return m["taken"]
    n = re.search(r"(\d{4})-(\d\d)-(\d\d) (\d\d)\.(\d\d)\.(\d\d)", Path(path).name)
    return "{}:{}:{} {}:{}:{}".format(*n.groups()) if n else None


def when(path: str, m: Metrics) -> datetime | None:
    """Capture time as a datetime, or None."""
    try:
        parts = map(int, re.findall(r"\d+", capture_time(path, m) or "")[:6])
        return datetime(*parts)  # ty: ignore[invalid-argument-type]  # it can't tell that there are at most six
    except (TypeError, ValueError):
        return None


def gap_label(times: Collection[datetime | None]) -> str:
    """How far apart the first and last of these capture times are, as a key for breakdown()."""
    known = [t for t in times if t]
    if len(known) < len(times):
        return "unknown"
    seconds = (max(known) - min(known)).total_seconds()
    return next(label for limit, label in GAPS.items() if seconds <= limit)


def breakdown(
    files: Collection[str], metrics: Mapping[str, Metrics], groups: list[Group], poor: dict[str, list[str]]
) -> None:
    """Counts per capture year, and how far apart in time the similar shots are. No filenames."""
    year = {p: t.year if (t := when(p, metrics[p])) else "none" for p in files}
    kinds = {r["path"]: g["kind"] for g in groups for r in g["rejects"]} | dict.fromkeys(poor, "poor")
    print(f"{'year':>6} {'files':>6} {'exact':>6} {'similar':>8} {'poor':>6}")
    for y in sorted(set(year.values()), key=str):
        c = [kinds.get(p) for p in files if year[p] == y]
        print(f"{y:>6} {len(c):>6} {c.count('exact'):>6} {c.count('similar'):>8} {c.count('poor'):>6}")
    gaps = Counter(gap_label([when(p, metrics[p]) for p in members(g)]) for g in groups if g["kind"] == "similar")
    print("Similar groups taken:", ", ".join(f"{gaps[k]} {k}" for k in [*GAPS.values(), "unknown"]))
    reasons = Counter(w.split(" (")[0] for why in poor.values() for w in why)
    print("Poor quality:", ", ".join(f"{n} {w}" for w, n in sorted(reasons.items())))


def keeper_rank(path: str, m: Metrics, size: int, biggest: int) -> tuple[float, ...]:
    """Sort key for similar shots: the highest is kept. Earlier entries matter more."""
    return (
        round(m.get("duration", 0)),  # the longest video
        m["w"] * m["h"] >= 0.9 * biggest,  # full resolution, or close to it
        bool(m["taken"]),  # still has its capture date
        ext(path) in HEIC,  # the phone's original, not a converted copy
        m.get("sharp", 0),
        size,
    )


def compare(path: str, keep: str, metrics: Mapping[str, Metrics]) -> Reject:
    """-> the report entry for a similar shot: {path, why}, plus unsure if the user should decide."""
    m, keep_m = metrics[path], metrics[keep]
    taken, keep_taken = when(path, m), when(keep, keep_m)
    if taken and keep_taken:
        apart = abs(taken - keep_taken)
        if apart.total_seconds() > 86400:  # re-saved copy or just a lookalike
            return {"path": path, "why": f"looks similar, but dated {apart.days}+ days apart", "unsure": True}
    keep_time = capture_time(keep, keep_m)
    same_time = keep_time and capture_time(path, m) == keep_time
    resized = (m["w"], m["h"]) != (keep_m["w"], keep_m["h"])
    return {"path": path, "why": "smaller copy of the same shot" if same_time and resized else "similar shot"}


def decide(
    files: Mapping[str, int],
    metrics: Mapping[str, Metrics],
    exact: list[list[str]],
    similar: list[list[str]],
    live: Collection[str] = (),
) -> list[Group]:
    """-> list of {keep, rejects:[{path, why}], kind}. A file is rejected at most once, and never a keeper."""
    groups: list[Group] = []
    gone: set[str] = set()
    kept: set[str] = set()
    for g in exact:
        if len(g) < 2:
            continue
        # identical bytes: prefer a whole Live Photo, then the copy filed in the deepest folder, then the plainest name
        keep = min(g, key=lambda p: (p not in live, -len(Path(p).parts), len(Path(p).name), p))
        rejects = [p for p in g if p != keep]
        gone.update(rejects)
        kept.add(keep)
        groups.append(
            {"kind": "exact", "keep": keep, "rejects": [{"path": p, "why": "identical file"} for p in rejects]}
        )
    for g in similar:
        g = [p for p in g if p not in gone and "error" not in metrics[p]]
        if len(g) < 2:
            continue
        biggest = max(metrics[p]["w"] * metrics[p]["h"] for p in g)
        ranks = {p: keeper_rank(p, metrics[p], files[p], biggest) for p in g}
        keep = max(g, key=ranks.__getitem__)
        rejects = [compare(p, keep, metrics) for p in g if p != keep and p not in kept]
        if rejects:
            kept.add(keep)
            gone.update(r["path"] for r in rejects)
            groups.append({"kind": "similar", "keep": keep, "rejects": rejects})
    return groups


def thumb(path: str, outdir: Path) -> None:
    dest = thumb_path(path, outdir)
    if not dest.exists():
        try:
            if ext(path) in VIDEO:
                run(["ffmpeg", "-v", "error", "-y", "-i", path, "-frames:v", "1", "-vf", "scale=320:-2", str(dest)])
            else:
                with Image.open(path) as im:
                    im.draft("RGB", (640, 640))
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    im.thumbnail((320, 320))
                    im.save(dest, quality=80, icc_profile=im.info.get("icc_profile"))
        except Exception:
            pass  # unreadable file: the review shows its name without a picture


def write_report(
    outdir: Path,
    folders: list[Path],
    files: Mapping[str, int],
    metrics: Mapping[str, Metrics],
    groups: list[Group],
    poor: dict[str, list[str]],
    live: dict[str, str],
) -> dict[str, int]:
    """Write report.json and the thumbnails review.py shows. -> summary counts"""
    shown = sorted({p for g in groups for p in members(g)} | set(poor))
    (outdir / "thumbs").mkdir(exist_ok=True)

    def prepare(path: str) -> FileInfo:
        thumb(path, outdir)
        return {"fingerprint": fingerprint(path)}

    with ThreadPoolExecutor(8) as ex:
        prepared = progress("thumbnails", ex.map(prepare, shown), len(shown))
        extra = dict(zip(shown, prepared, strict=True))
    rejects = {
        kind: [r["path"] for g in groups if g["kind"] == kind for r in g["rejects"]] for kind in ("exact", "similar")
    }
    rejected = {*rejects["exact"], *rejects["similar"], *poor}
    summary = {
        "scanned": len(files),
        "exact_duplicates": len(rejects["exact"]),
        "similar": len(rejects["similar"]),
        "poor_quality": len(poor),
        "rejected_files": len(rejected),
        "rejected_mb": round(sum(files[p] for p in rejected) / 1e6),
    }
    (outdir / "report.json").write_text(
        json.dumps(
            {
                "summary": summary,
                "folders": [str(f) for f in folders],
                "groups": groups,
                "poor": poor,
                "live": live,
                "files": {
                    p: {
                        **metrics[p],
                        **extra.get(p, {}),
                        "bytes": files[p],
                        "capture_time": capture_time(p, metrics[p]),
                    }
                    for p in files
                },
            },
            indent=1,
        ),
        "utf-8",
    )
    return summary


def load_cache(file: Path) -> dict[str, Metrics]:
    try:
        cache = json.loads(file.read_text("utf-8"))
    except (FileNotFoundError, ValueError):  # versions up to 0.7.1 could leave half a file: measure again
        return {}
    return cache if isinstance(cache, dict) else {}


def score(stats: Mapping[str, os.stat_result], cache_file: Path) -> dict[str, Metrics]:
    """-> {path: metrics}, measuring only the files that are not in the cache yet, or could not be read last time."""
    cache = load_cache(cache_file)
    key = {p: f"{CACHE_VERSION}|{p}|{s.st_size}|{s.st_mtime_ns}" for p, s in stats.items()}
    todo = [p for p in stats if "error" in cache.get(key[p], {"error": ""})]
    photos = [p for p in todo if ext(p) in PHOTO]
    videos = [p for p in todo if ext(p) in VIDEO]
    step(1, f"measuring quality. {len(stats)} files, {len(todo)} of them to measure")
    saved = time.monotonic()

    def add(path: str, m: Metrics) -> None:
        nonlocal saved
        cache[key[path]] = m
        if time.monotonic() - saved > SAVE_SECONDS:
            write_safely(cache_file, json.dumps(cache))
            saved = time.monotonic()

    try:
        with ProcessPoolExecutor() as ex:
            for p, m in zip(
                photos, progress("photos", ex.map(analyze_photo, photos, chunksize=8), len(photos)), strict=True
            ):
                add(p, m)
        with ThreadPoolExecutor(8) as ex:
            for p, m in zip(videos, progress("videos", ex.map(analyze_video, videos), len(videos)), strict=True):
                add(p, m)
    finally:  # keep finished work if interrupted
        write_safely(cache_file, json.dumps(cache))
    return {p: cache[key[p]] for p in stats}


def make_previews(photos: list[str], folder: Path) -> dict[str, str]:
    """Fill `folder` with a preview of each photo and nothing else. -> {preview: photo}"""
    folder.mkdir(exist_ok=True)
    with ProcessPoolExecutor() as ex:
        made = ex.map(preview, photos, [folder] * len(photos), chunksize=8)
        made = progress("HEIC and very large photos prepared", made, len(photos))
        previews = {small: photo for photo, small in zip(photos, made, strict=True) if small}
    for old in folder.iterdir():  # of photos that have since moved, or from scanning another folder
        if str(old) not in previews:
            old.unlink()
    return previews


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("-o", "--out", required=True, type=Path)
    a = ap.parse_args(argv)
    roots = [d.resolve(strict=True) for d in a.dirs]
    outdir = a.out.resolve()
    if any(outdir.is_relative_to(r) for r in roots):
        sys.exit("OUTDIR must be outside the scanned folders")
    outdir.mkdir(parents=True, exist_ok=True)

    # Macs add a ._ file beside each file on some drives; it has the same extension but is not a photo
    found = (p for r in roots for p in media_in(r) if not in_apple_photos(p) and not p.name.startswith("._"))
    stats = dict(sorted((str(p), p.stat()) for p in found))
    if not stats:
        sys.exit("No photos or videos found. Photos kept in Apple Photos can't be scanned.")
    files = {p: s.st_size for p, s in stats.items()}
    metrics = score(stats, outdir / "cache.json")
    live = live_pairs(files, metrics)
    for video in live.values():  # goes wherever its photo goes
        del files[video]

    step(2, "finding identical files")
    exact = czkawka("dup", roots, files)
    step(3, "finding similar photos")
    readable = {p: m for p in files if ext(p) in PHOTO and "error" not in (m := metrics[p])}
    unfit = [p for p, m in readable.items() if ext(p) in HEIC or m["w"] * m["h"] > CZKAWKA_PIXELS]
    preview_dir = outdir / "heic-previews"
    previews = make_previews(unfit, preview_dir)
    image_dirs = [*roots, preview_dir] if unfit else roots
    # Triangle: the default Nearest filter misses resized copies of finely detailed photos
    similar = czkawka("image", image_dirs, files, "-z", "Triangle", "-s", str(SIMILARITY), aliases=previews)
    step(4, "finding similar videos")
    similar += czkawka("video", roots, files)
    groups = decide(files, metrics, exact, similar, live)
    rejected = {r["path"] for g in groups for r in g["rejects"]}
    poor = {p: why for p in files if p not in rejected and (why := problems(metrics[p]))}
    poor = dict(sorted(poor.items(), key=lambda kv: metrics[kv[0]].get("sharp", -1)))
    step(5, "preparing the review")
    print(json.dumps(write_report(outdir, roots, files, metrics, groups, poor, live), indent=1))
    breakdown(files, metrics, groups, poor)


if __name__ == "__main__":
    main()
