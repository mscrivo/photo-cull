"""Find duplicate, near-duplicate and poor-quality photos/videos. READ-ONLY on the scanned folders.

    python cull.py DIR [DIR ...] -o OUTDIR

Writes OUTDIR/report.html, report.json, thumbs/ and cache.json. Never moves or deletes media.
Needs: pillow, pillow-heif, numpy, ffmpeg/ffprobe, czkawka CLI (winget install qarmin.czkawka.cli).
"""
import argparse, hashlib, html, json, os, re, shutil, statistics, subprocess, sys, tempfile, tomllib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()

VERSION = tomllib.loads((Path(__file__).parent / "pyproject.toml").read_text("utf-8"))["project"]["version"]
HEIC = {".heic", ".heif"}
PHOTO = {".jpg", ".jpeg", ".png", ".gif"} | HEIC
VIDEO = {".mp4", ".mov"}

# Tuning knobs: every camera and photographer differs, so expect to adjust these.
BLUR_CUTOFF = 60.0      # photo sharpness below this is flagged; raise to flag more
VIDEO_BLUR_CUTOFF = 8.0  # ffmpeg blurdetect above this is flagged; lower to flag more
SHORT_SECONDS = 2.0
LIVE_SECONDS = 5        # a .mov this short, named like the photo next to it, is the moving half of a Live Photo
SIMILARITY = 30         # czkawka max difference, 0-40; lower for stricter matches
NEAR_MISSES = 40        # photos just above BLUR_CUTOFF shown in the report, for tuning

CACHE_VERSION = 1       # bump when the metrics below change


def sharpness(gray):
    """Detail in the sharpest tenth of the frame, so a soft background alone isn't 'blurry'.
    Takes the weaker of the two directions, because motion blur only smears one of them."""
    h, w = gray.shape
    if h < 16 or w < 16:
        return 0.0
    dx = gray[1:-1, 2:] - 2 * gray[1:-1, 1:-1] + gray[1:-1, :-2]
    dy = gray[2:, 1:-1] - 2 * gray[1:-1, 1:-1] + gray[:-2, 1:-1]
    tiles = [min(float(tx.var()), float(ty.var()))
             for rx, ry in zip(np.array_split(dx, 8), np.array_split(dy, 8))
             for tx, ty in zip(np.array_split(rx, 8, axis=1), np.array_split(ry, 8, axis=1))]
    return float(np.percentile(tiles, 90))


def load_gray(im):
    im.draft("L", (1024, 1024))
    im = im.convert("L")
    im.thumbnail((1024, 1024), Image.Resampling.BOX)
    return im


def analyze_photo(path):
    try:
        with Image.open(path) as im:
            w, h = im.size
            taken = im.getexif().get_ifd(0x8769).get(36867)
            gray = np.asarray(load_gray(im), dtype=np.float32)
    except Exception as e:  # any decode failure means the same thing here
        return {"error": f"{type(e).__name__}: {e}"}
    p5, p95 = np.percentile(gray, [5, 95])
    return {"w": w, "h": h, "taken": str(taken).strip("\0 ") if taken else None,
            "sharp": round(sharpness(gray), 2), "p5": float(p5), "p95": float(p95)}


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def analyze_video(path):
    p = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height:format=duration:format_tags=creation_time", "-of", "json", path])
    try:
        info = json.loads(p.stdout)
        out = {"w": info["streams"][0]["width"], "h": info["streams"][0]["height"],
               "duration": float(info["format"]["duration"]),
               "taken": info["format"].get("tags", {}).get("creation_time")}
    except (ValueError, KeyError, IndexError):
        return {"error": p.stderr.strip()[:200] or "no readable video stream"}
    # ponytail: keyframes only (~1/s on phones), so damage between keyframes is missed; decode all if it matters
    p = run(["ffmpeg", "-v", "error", "-threads", "2", "-skip_frame", "nokey", "-i", path, "-an",
             "-vf", "scale=480:-2,format=yuv420p,signalstats,blurdetect,metadata=print:file=-",
             "-fps_mode", "passthrough", "-f", "null", "-"])
    def values(key):
        return [float(v) for v in re.findall(rf"^lavfi\.{key}=(-?[\d.]+)", p.stdout, re.M)]
    luma, diff, blur = values(r"signalstats\.YAVG"), values(r"signalstats\.YDIF")[1:], values("blur")
    if not luma:
        return {"error": p.stderr.strip()[:200] or "no decodable frames"}
    out["black"] = sum(v < 24 for v in luma) / len(luma)
    out["motion"] = statistics.median(diff) if len(diff) >= 2 else None
    out["blur"] = round(statistics.median(blur), 2) if blur else None
    return out


def problems(m):
    """Reasons a file looks poor. Empty means fine."""
    if "error" in m:
        return ["damaged or unreadable"]
    out = []
    if "duration" in m:
        if m["duration"] < SHORT_SECONDS:
            out.append(f"very short ({m['duration']:.1f}s)")
        if m["black"] >= 0.8:
            out.append("mostly black")
        else:
            if m["motion"] is not None and m["motion"] < 0.3:
                out.append("frozen picture")
            if m["blur"] is not None and m["blur"] > VIDEO_BLUR_CUTOFF:
                out.append("blurry")
        return out
    if m["p95"] < 40:
        out.append("very dark")
    elif m["p5"] > 235:
        out.append("blown out")
    elif m["sharp"] < BLUR_CUTOFF:
        out.append("blurry")
    return out


def live_pairs(paths, metrics):
    """-> {photo: its Live Photo video}. The two halves are judged, moved and restored as one."""
    photos = {os.path.normcase(os.path.splitext(p)[0]): p for p in paths if Path(p).suffix.lower() in PHOTO}
    return {photos[k]: p for p in paths if Path(p).suffix.lower() == ".mov" and metrics[p].get("duration", 99) <= LIVE_SECONDS
            and (k := os.path.normcase(os.path.splitext(p)[0])) in photos}


def preview(path, folder):
    """Small JPEG stand-in for a HEIC photo, which the czkawka CLI can't read. -> its path, or None if unreadable."""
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


def czkawka(kind, dirs, files, *extra, aliases=None):
    """-> groups of paths, spelled as in `files` (czkawka lowercases parts of Windows paths).
    `aliases` maps stand-in files to the real ones."""
    real = {os.path.normcase(p): p for p in files} | {os.path.normcase(k): v for k, v in (aliases or {}).items()}
    exe = shutil.which("windows_czkawka_cli") or shutil.which("czkawka_cli")
    if not exe:
        sys.exit("czkawka CLI not found: winget install qarmin.czkawka.cli")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.json"
        cmd = [exe, kind]
        for d in dirs:
            cmd += ["-d", str(d)]
        p = run(cmd + ["-m", "1", "-N", "-W", "-C", str(out), *extra])
        if p.returncode:
            sys.exit(f"czkawka {kind} failed ({p.returncode}):\n{p.stdout[-1000:]}{p.stderr[-1000:]}")
        data = json.loads(out.read_text("utf-8")) if out.exists() else []
    groups = []
    def walk(node):  # each mode nests its groups differently; a group is always a list of {path: ...}
        if isinstance(node, list) and node and all(isinstance(x, dict) and "path" in x for x in node):
            groups.append([real[k] for x in node if (k := os.path.normcase(os.path.normpath(x["path"]))) in real])
        elif isinstance(node, (list, dict)):
            for x in node.values() if isinstance(node, dict) else node:
                walk(x)
    walk(data)
    return groups


def capture_time(path, m):
    if m.get("taken"):
        return m["taken"]
    n = re.search(r"(\d{4})-(\d\d)-(\d\d) (\d\d)\.(\d\d)\.(\d\d)", Path(path).name)
    return "{}:{}:{} {}:{}:{}".format(*n.groups()) if n else None


def when(path, m):
    """Capture time as a datetime, or None."""
    try:
        return datetime(*map(int, re.findall(r"\d+", capture_time(path, m) or "")[:6]))
    except (TypeError, ValueError):
        return None


def breakdown(files, metrics, groups, poor):
    """Counts per capture year, and how far apart in time the similar shots are. No filenames."""
    year = {p: t.year if (t := when(p, metrics[p])) else "none" for p in files}
    kinds = {r["path"]: g["kind"] for g in groups for r in g["rejects"]} | dict.fromkeys(poor, "poor")
    print(f"{'year':>6} {'files':>6} {'exact':>6} {'similar':>8} {'poor':>6}")
    for y in sorted(set(year.values()), key=str):
        c = [kinds.get(p) for p in files if year[p] == y]
        print(f"{y:>6} {len(c):>6} {c.count('exact'):>6} {c.count('similar'):>8} {c.count('poor'):>6}")
    gaps = {"within a minute": 0, "within an hour": 0, "within a day": 0, "over a day apart": 0, "unknown": 0}
    for g in groups:
        if g["kind"] == "similar":
            t = [when(p, metrics[p]) for p in [g["keep"], *(r["path"] for r in g["rejects"])]]
            s = (max(t) - min(t)).total_seconds() if all(t) else None
            gaps["unknown" if s is None else "within a minute" if s <= 60 else "within an hour" if s <= 3600
                 else "within a day" if s <= 86400 else "over a day apart"] += 1
    print("Similar groups taken:", ", ".join(f"{n} {k}" for k, n in gaps.items()))
    why = [w.split(" (")[0] for ws in poor.values() for w in ws]
    print("Poor quality:", ", ".join(f"{why.count(w)} {w}" for w in sorted(set(why))))


def decide(files, metrics, exact, similar, live=()):
    """-> list of {keep, rejects:[{path, why}], kind}. A file is rejected at most once, and never a keeper."""
    groups, gone, kept = [], set(), set()
    for g in exact:
        if len(g) < 2:
            continue
        # identical bytes: prefer a whole Live Photo, then the copy filed in the deepest folder, then the plainest name
        keep = min(g, key=lambda p: (p not in live, -len(Path(p).parts), len(Path(p).name), p))
        rejects = [p for p in g if p != keep]
        gone.update(rejects); kept.add(keep)
        groups.append({"kind": "exact", "keep": keep,
                       "rejects": [{"path": p, "why": "identical file"} for p in rejects]})
    for g in similar:
        g = [p for p in g if p not in gone and "error" not in metrics[p]]
        if len(g) < 2:
            continue
        biggest = max(metrics[p]["w"] * metrics[p]["h"] for p in g)
        def rank(p):
            m = metrics[p]
            return (round(m.get("duration", 0)), m["w"] * m["h"] >= 0.9 * biggest, bool(m["taken"]),
                    Path(p).suffix.lower() in HEIC, m.get("sharp", 0), files[p])
        keep = max(g, key=rank)
        kt, km = capture_time(keep, metrics[keep]), metrics[keep]
        rejects = []
        for p in g:
            if p == keep or p in kept:
                continue
            m = metrics[p]
            same = kt and capture_time(p, m) == kt and (m["w"], m["h"]) != (km["w"], km["h"])
            r = {"path": p, "why": "smaller copy of the same shot" if same else "similar shot"}
            a, b = when(p, m), when(keep, km)
            if a and b and abs(a - b).total_seconds() > 86400:  # re-saved copy or just a lookalike: let the user decide
                r.update(why=f"looks similar, but dated {max(1, abs(a - b).days)}+ days apart", unsure=True)
            rejects.append(r)
        if rejects:
            kept.add(keep); gone.update(r["path"] for r in rejects)
            groups.append({"kind": "similar", "keep": keep, "rejects": rejects})
    return groups


def thumb(path, outdir):
    name = hashlib.sha1(path.encode()).hexdigest()[:16] + ".jpg"
    dest = outdir / "thumbs" / name
    if not dest.exists():
        try:
            if Path(path).suffix.lower() in VIDEO:
                run(["ffmpeg", "-v", "error", "-y", "-i", path, "-frames:v", "1", "-vf", "scale=320:-2", str(dest)])
            else:
                with Image.open(path) as im:
                    im.draft("RGB", (640, 640))
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    im.thumbnail((320, 320))
                    im.save(dest, quality=80, icc_profile=im.info.get("icc_profile"))
        except Exception:
            pass  # unreadable file: the report shows its name without a picture
    return path, f"thumbs/{name}" if dest.exists() else None


CSS = """:root{color-scheme:light dark}body{font:15px/1.5 system-ui;margin:2rem auto;max-width:1200px;padding:0 1rem}
.g{display:flex;flex-wrap:wrap;gap:12px;padding:12px 0;border-bottom:1px solid #8884}
figure{margin:0;width:220px}figure img{width:100%;height:170px;object-fit:contain;background:#8882;border:3px solid #c0392b}
.keep img{border-color:#27ae60}.near img{border-color:#8886}figcaption{font-size:12px;overflow-wrap:anywhere}"""


def write_report(outdir, files, metrics, groups, poor, near, roots, live):
    shown = {p for g in groups for p in [g["keep"], *(r["path"] for r in g["rejects"])]} | set(poor) | set(near)
    (outdir / "thumbs").mkdir(exist_ok=True)
    with ThreadPoolExecutor(8) as ex:
        thumbs = dict(ex.map(lambda p: thumb(p, outdir), sorted(shown)))

    def fig(p, label, cls=""):
        m = metrics[p]
        rel = next((os.path.relpath(p, r) for r in roots if Path(p).is_relative_to(r)), p)
        bits = [f"{m['w']}×{m['h']}" if "w" in m else "", f"{files[p] / 1e6:.1f} MB",
                f"sharpness {m['sharp']:.0f}" if "sharp" in m else "",
                f"{m['duration']:.0f}s, blur {m['blur']}" if "duration" in m else ""]
        img = f'<img loading="lazy" src="{thumbs[p]}" alt="">' if thumbs.get(p) else ""
        return (f'<figure class="{cls}"><a href="{html.escape(Path(p).as_uri())}">{img}</a><figcaption>'
                f'<b>{html.escape(label)}</b><br>{html.escape(rel)}<br>{", ".join(filter(None, bits))}</figcaption></figure>')

    def section(title, note, body):
        return f"<h2>{title}</h2><p>{note}</p>{body or '<p>None found.</p>'}"

    def group_html(kind):
        return "".join('<div class="g">' + fig(g["keep"], "KEEP", "keep")
                       + "".join(fig(r["path"], r["why"]) for r in g["rejects"]) + "</div>"
                       for g in groups if g["kind"] == kind)

    rejected = {r["path"] for g in groups for r in g["rejects"]} | set(poor)
    dup = sum(len(g["rejects"]) for g in groups if g["kind"] == "exact")
    sim = sum(len(g["rejects"]) for g in groups if g["kind"] == "similar")
    summary = {"scanned": len(files), "exact_duplicates": dup, "similar": sim, "poor_quality": len(poor),
               "rejected_files": len(rejected), "rejected_mb": round(sum(files[p] for p in rejected) / 1e6)}
    page = [f"<!doctype html><meta charset=utf-8><title>Photo cull report</title><style>{CSS}</style>",
            f"<h1>Photo cull report</h1><p>{len(files)} files scanned. {len(rejected)} suggested for removal "
            f"({summary['rejected_mb']} MB). Nothing has been moved or deleted.</p>",
            section("Exact duplicates", f"{dup} files are byte-for-byte copies of the green one.", group_html("exact")),
            section("Similar shots", f"{sim} files look like the green one, which is the suggested keeper.", group_html("similar")),
            section("Poor quality", f"{len(poor)} files, worst first.",
                    '<div class="g">' + "".join(fig(p, ", ".join(poor[p])) for p in poor) + "</div>" if poor else ""),
            section("Not flagged, but close", f"The {len(near)} photos just above the blur cutoff of {BLUR_CUTOFF:g}. "
                    "Bad photos here mean the cutoff should go up; good photos flagged above mean it should go down.",
                    '<div class="g">' + "".join(fig(p, "close call", "near") for p in near) + "</div>" if near else "")]
    (outdir / "report.html").write_text("\n".join(page), "utf-8")
    (outdir / "report.json").write_text(json.dumps({
        "summary": summary, "groups": groups, "poor": poor, "live": live,
        "files": {p: {**metrics[p], "bytes": files[p], "capture_time": capture_time(p, metrics[p])} for p in files},
    }, indent=1), "utf-8")
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("-o", "--out", required=True, type=Path)
    a = ap.parse_args(argv)
    roots = [d.resolve(strict=True) for d in a.dirs]
    outdir = a.out.resolve()
    if any(outdir.is_relative_to(r) for r in roots):
        sys.exit("OUTDIR must be outside the scanned folders")
    outdir.mkdir(parents=True, exist_ok=True)

    stats = {str(p): p.stat() for r in roots for p in r.rglob("*")
             if p.suffix.lower() in PHOTO | VIDEO and p.is_file()}
    files = {p: s.st_size for p, s in sorted(stats.items())}
    if not files:
        sys.exit("No photos or videos found")

    cache_file = outdir / "cache.json"
    cache = json.loads(cache_file.read_text("utf-8")) if cache_file.exists() else {}
    key = {p: f"{CACHE_VERSION}|{p}|{s.st_size}|{s.st_mtime_ns}" for p, s in stats.items()}
    todo = [p for p in files if key[p] not in cache]
    photos = [p for p in todo if Path(p).suffix.lower() in PHOTO]
    videos = [p for p in todo if Path(p).suffix.lower() in VIDEO]
    print(f"{len(files)} files, {len(photos)} photos and {len(videos)} videos to score", flush=True)
    try:
        with ProcessPoolExecutor() as ex:
            for p, m in zip(photos, ex.map(analyze_photo, photos, chunksize=8)):
                cache[key[p]] = m
        with ThreadPoolExecutor(8) as ex:
            for p, m in zip(videos, ex.map(analyze_video, videos)):
                cache[key[p]] = m
    finally:  # keep finished work if interrupted
        cache_file.write_text(json.dumps(cache), "utf-8")
    metrics = {p: cache[key[p]] for p in files}
    live = live_pairs(files, metrics)
    for video in live.values():  # goes wherever its photo goes
        del files[video]

    print("Finding duplicates", flush=True)
    exact = czkawka("dup", roots, files)
    # Triangle: the default Nearest filter misses resized copies of finely detailed photos
    heic = [p for p in files if Path(p).suffix.lower() in HEIC and "error" not in metrics[p]]
    previews = outdir / "heic-previews"
    previews.mkdir(exist_ok=True)
    with ProcessPoolExecutor() as ex:
        aliases = {a: p for p, a in zip(heic, ex.map(preview, heic, [previews] * len(heic), chunksize=8)) if a}
    for old in previews.iterdir():  # of photos that have since moved, or from scanning another folder
        if str(old) not in aliases:
            old.unlink()
    similar = czkawka("image", roots + [previews] * bool(heic), files, "-z", "Triangle", "-s", str(SIMILARITY),
                      aliases=aliases) + czkawka("video", roots, files)
    groups = decide(files, metrics, exact, similar, live)
    rejected = {r["path"] for g in groups for r in g["rejects"]}
    poor = {p: why for p in files if p not in rejected and (why := problems(metrics[p]))}
    poor = dict(sorted(poor.items(), key=lambda kv: metrics[kv[0]].get("sharp", -1)))
    near = sorted((p for p in files if p not in rejected and p not in poor and "sharp" in metrics[p]),
                  key=lambda p: metrics[p]["sharp"])[:NEAR_MISSES]
    print(json.dumps(write_report(outdir, files, metrics, groups, poor, near, roots, live), indent=1))
    breakdown(files, metrics, groups, poor)
    print(outdir / "report.html")


if __name__ == "__main__":
    main()
