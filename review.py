"""Review cull.py's suggestions in the browser and move the ticked files to a quarantine folder.

    python review.py REPORTDIR -q QUARANTINEDIR

Files are only ever moved, never deleted. QUARANTINEDIR/log.json records every move, and Undo reverses them.
Keep QUARANTINEDIR outside any synced folder (Dropbox, OneDrive...), or the files stay in the cloud.
"""
import argparse, bisect, hashlib, html, io, json, mimetypes, os, re, secrets, shutil, sys, threading, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import numpy as np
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

COMPARE_CSS = """
html:has(#cmp[open]){overflow:hidden}
#cmp{box-sizing:border-box;width:100vw;height:100vh;max-width:none;max-height:none;border:0;padding:10px;background:#111;color:#eee}
#cmp[open]{display:flex;flex-direction:column;gap:8px}
#bar{display:flex;gap:12px;align-items:center;font-size:14px}#bar span:last-of-type{margin-left:auto;color:#aaa}
#grid{flex:1;min-height:0;display:grid;gap:10px;grid-auto-rows:minmax(0,1fr)}
.cell{display:flex;flex-direction:column;min-width:0;min-height:0;text-align:center;font-size:13px}
.pic{flex:1;min-height:0;overflow:hidden;border:4px solid #27ae60;cursor:zoom-in}.rm .pic{border-color:#c0392b}
.pic>*{display:block;border:0;background:none;width:100%;height:100%;object-fit:contain}.zoom .pic{cursor:zoom-out}.zoom .pic img{transform:scale(4)}
.cell button{font-size:16px;padding:6px 18px;margin:6px;background:#27ae60;color:#fff;border:0;border-radius:4px;cursor:pointer}
.rm button{background:#c0392b}.cell button:disabled{background:#555;cursor:default}
"""
QUARANTINE_CSS = """
.q{max-width:1600px}.skim{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:18px 12px}
.q .g{flex-direction:column;gap:4px;padding:0;border:0}.q figure{width:auto}.q .g .cmp{align-self:start;font-size:13px;padding:3px 10px}
.q label img,.q .no{height:150px;border-color:#8888}.q figure:has(:checked) img,.q figure:has(:checked) .no{border-color:#27ae60;opacity:1}
.q .pic{border-color:#888}.q .rm .pic{border-color:#27ae60}.q .cell button{background:#555}.q .rm button{background:#27ae60}
"""
COMPARE_HTML = """<dialog id="cmp" aria-label="Compare"><div id="bar"><button id="prev">&larr; Previous</button>
<button id="next">Next &rarr;</button><b id="where" role="status"></b>
<span>Click a photo to zoom them all &middot; &larr; &rarr; change group &middot; 1-9 switch &middot; Esc close</span>
<button id="shut">Close</button></div><div id="grid"></div></dialog>"""
COMPARE_JS = """
const dlg=document.getElementById('cmp'),grid=document.getElementById('grid'),where=document.getElementById('where'),sets=$('.g');let at=0;
const clear=()=>{$('video',grid).forEach(v=>{v.removeAttribute('src');v.load()});grid.replaceChildren();grid.classList.remove('zoom')};
const show=i=>{
 if(i<0)return;
 if(i>=sets.length)return dlg.close();
 at=i;clear();
 const figs=$('figure',sets[i]),n=figs.length;
 grid.style.gridTemplateColumns=`repeat(${n<4?n:Math.ceil(Math.sqrt(n))},minmax(0,1fr))`;
 const head=()=>where.textContent=`${i+1} of ${sets.length}`+(sets[i].classList.contains('bad')?' - removing all of them':'');
 figs.forEach((f,j)=>{
  const box=f.querySelector('input'),cell=document.createElement('div'),pic=document.createElement('div'),b=document.createElement('button'),info=document.createElement('div');
  const m=document.createElement(f.dataset.v?'video':'img');
  if(f.dataset.v){m.controls=true;m.muted=true}else{m.alt=f.dataset.i;m.draggable=false}
  m.src='/full/'+f.dataset.h;cell.className='cell';pic.className='pic';info.textContent=f.dataset.i;
  if(!box){b.disabled=true;b.textContent='Stays'}
  const sync=()=>{if(!box)return head();cell.classList.toggle('rm',box.checked);b.textContent=`${j+1}: ${WORDS[+box.checked]}`;head()};
  b.onclick=()=>{box.checked=!box.checked;refresh();sync()};
  pic.append(m);cell.append(pic,b,info);grid.append(cell);sync();
 });
 if(sets[i+1])$('figure',sets[i+1]).forEach(f=>{if(!f.dataset.v)new Image().src='/full/'+f.dataset.h});
};
sets.forEach((g,i)=>g.querySelector('.cmp').onclick=()=>{dlg.showModal();show(i)});
document.getElementById('prev').onclick=()=>show(at-1);document.getElementById('next').onclick=()=>show(at+1);
document.getElementById('shut').onclick=()=>dlg.close();
dlg.onclose=()=>{clear();sets[at].scrollIntoView({block:'center'})};
grid.onclick=e=>{if(e.target.tagName=='IMG'){grid.classList.toggle('zoom');aim(e)}};
const aim=e=>{const p=e.target.closest('.pic');if(!p)return;const r=p.getBoundingClientRect();
 $('img',grid).forEach(m=>m.style.transformOrigin=`${(e.clientX-r.left)/r.width*100}% ${(e.clientY-r.top)/r.height*100}%`)};
grid.onmousemove=e=>{if(grid.classList.contains('zoom'))aim(e)};
dlg.onkeydown=e=>{if(e.ctrlKey||e.altKey||e.metaKey||e.target.tagName=='VIDEO')return;
 if(e.key=='ArrowRight')show(at+1);else if(e.key=='ArrowLeft')show(at-1);
 else if(/^[1-9]$/.test(e.key))$('.cell button',grid)[e.key-1]?.click();else return;e.preventDefault()};
"""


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
            x = a[max(0, dy):n + min(0, dy), max(0, dx):n + min(0, dx)]
            y = b[max(0, -dy):n + min(0, -dy), max(0, -dx):n + min(0, -dx)]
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
        self.items = [{"kind": g["kind"], "paths": [g["keep"]] + [r["path"] for r in g["rejects"]],
                       "why": {r["path"]: r["why"] for r in g["rejects"]},
                       "unsure": [r["path"] for r in g["rejects"] if r.get("unsure")]} for g in data["groups"]]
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
        lo, hi = (bisect.bisect_left(self.timeline, t - NEAR, key=lambda x: x[0]),
                  bisect.bisect_right(self.timeline, t + NEAR, key=lambda x: x[0]))
        near = [(q, u) for u, q in self.timeline[lo:hi] if q != path and q not in self.poor and os.path.exists(q)
                and self.files[q]["sharp"] > SHARPER * self.files[path]["sharp"]]
        mine = self.signature(path, at) if near else None
        if mine is None:
            return []
        scored = [(alike(mine, s), q, abs((u - t).total_seconds())) for q, u in near if (s := self.signature(q)) is not None]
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
            emptied = [i for i in self.items if i["kind"] != "poor" and ticked & set(i["paths"])
                       and not any(p not in ticked and os.path.exists(p) for p in i["paths"])]
            if emptied and not remove_all:
                names = [Path(i["paths"][0]).name for i in emptied]
                raise NothingLeft(f"Nothing will be kept from {len(names)} group{'s' if len(names) > 1 else ''}:\n"
                                  + "\n".join(names[:10]) + ("\n..." if len(names) > 10 else "")
                                  + "\n\nRemove every photo in them?")
            for p in ticked:
                if not os.path.exists(p) or os.path.getsize(p) != self.files[p]["bytes"]:
                    raise ValueError(f"{Path(p).name} changed since the scan. Run cull.py again.")
            stamp = datetime.now().strftime("%Y-%m-%d %H.%M.%S.%f")
            moves = [{"from": p, "to": str(self.q / stamp / Path(p).relative_to(Path(p).anchor))} for p in sorted(ticked)]
            # the moving half of a Live Photo goes with its photo
            moves += [{"from": v, "to": str(self.q / stamp / Path(v).relative_to(Path(v).anchor)), "with": p}
                      for p in sorted(ticked) if (v := self.live.get(p)) and os.path.exists(v)]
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
            res = self.shift([(m["to"], m["from"]) for m in b["moves"]
                              if os.path.exists(m["to"]) or not os.path.exists(m["from"])])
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

    def page(self, kind, token, n=0):
        e = html.escape
        quar, now = kind == "quarantine", self.quarantined()
        waiting = {k: self.pending(k) for k in TITLES}
        counts = {k: len(v) for k, v in waiting.items()} | {"quarantine": len(now)}
        if quar:
            pages = max(1, -(-len(now) // SKIM))
            n = min(max(n, 0), pages - 1)
            reasons = {p: w for i in self.items for p, w in i["why"].items()}
            todo = [{"key": "", "paths": [p], "why": {p: reasons.get(p, "removed")}} for p in list(now)[n * SKIM:(n + 1) * SKIM]]
            where = f"Page {n + 1} of {pages}"
            if n:
                where = f'<a href="/?s=quarantine&amp;n={n - 1}">&larr; Newer</a> {where}'
            if n + 1 < pages:
                where += f' <a href="/?s=quarantine&amp;n={n + 1}">Older &rarr;</a>'
        else:
            todo = waiting[kind][:PAGE]
            total, left = sum(i["kind"] == kind for i in self.items), counts[kind]
            page_no = -(-(total - left) // PAGE) + 1
            pages = page_no - 1 + -(-left // PAGE)
            where = (f'<progress max="{total}" value="{total - left}"></progress> '
                     + ("Last page" if page_no == pages else f"Page {page_no} of {pages}") + f" ({left} left)") if left else ""
        refs = {}
        if kind == "poor":
            photos = [i["paths"][0] for i in todo if Path(i["paths"][0]).suffix.lower() in cull.PHOTO]
            with ThreadPoolExecutor(8) as ex:
                refs = dict(zip(photos, ex.map(self.better, photos)))
                list(ex.map(lambda p: cull.thumb(p, self.report), {q for r in refs.values() for q, _ in r}))
        rows = []
        for i in todo:
            figs = []
            for p in i["paths"]:
                m, why = self.files.get(p) or {"bytes": os.path.getsize(self.locate(p))}, i["why"].get(p)
                tick = not quar and why and p not in i.get("unsure", []) and refs.get(p) != []
                if p in refs:
                    why += " | better shot found" if refs[p] else " | no better shot found"
                size = f"{m['w']}×{m['h']}, " if "w" in m else ""
                if p in self.live:
                    size = "Live Photo, " + size
                t = f"thumbs/{digest(p)}.jpg"
                video = "duration" in m or Path(p).suffix.lower() in (".mp4", ".mov")
                info = f"{why or 'suggested keeper'} | {Path(p).name} | {size}{m['bytes'] / 1e6:.1f} MB"
                img = f'<img loading="lazy" src="/{t}" alt="">' if (self.report / t).exists() else '<div class="no">No preview</div>'
                figs.append(f'<figure data-h="{digest(p)}" data-v="{"1" if video else ""}" data-i="{e(info)}"><label>{img}<span><input type="checkbox" data-p="{e(p)}"{" checked" if tick else ""}> '
                            f'{"Put back" if quar else "Remove"}</span></label><br><b>{e(why or "suggested keeper")}</b><br>{e(Path(p).parent.name)}/{e(Path(p).name)}<br>'
                            f'{size}{m["bytes"] / 1e6:.1f} MB <button class="open" data-p="{e(p)}">Open</button></figure>')
                for shot, gap in refs.get(p, []):
                    m = self.files[shot]
                    info = f"stays: sharper, {gap:.0f}s apart | {Path(shot).name} | {m['w']}×{m['h']}, {m['bytes'] / 1e6:.1f} MB"
                    figs.append(f'<figure class="ref" data-h="{digest(shot)}" data-v="" data-i="{e(info)}">'
                                f'<img loading="lazy" src="/thumbs/{digest(shot)}.jpg" alt=""><b>stays: sharper, {gap:.0f}s apart</b><br>'
                                f'{e(Path(shot).parent.name)}/{e(Path(shot).name)}</figure>')
            rows.append(f'<div class="g" data-k="{i["key"]}">{"".join(figs)}'
                        f'<button class="cmp">{"View large" if len(figs) == 1 else "Compare"}</button></div>')
        tabs = "".join(f'<a href="/?s={k}"{" aria-current=page" if k == kind else ""}>{t} ({counts[k]})</a>' for k, t in [*TITLES.items(), ("quarantine", "Quarantine")])
        last = self.batches[-1] if self.batches else None
        undo = (f'<button id="undo">Undo last page ({sum(os.path.exists(m["to"]) for m in last["moves"])} removed)</button>'
                if last and not quar else "")
        go = '<button id="none">Untick all</button><button id="go"></button>' if todo else ""
        note = (" Photos start ticked only if a sharper shot of the same scene, shown beside them, is staying."
                if kind == "poor" else "")
        body = "".join(rows) or f"<p>{'The quarantine is empty.' if quar else 'Nothing left to review here.'}</p>"
        intro = (f"""Everything you removed, most recent first. Click a picture to pick it, then put it back where it came from.
Nothing else here changes. The files are in {e(str(self.q))}.""" if quar else
                 f"""Click a picture to switch it between <b style="color:#27ae60">keep</b> and <b style="color:#c0392b">remove</b>.
The button below handles this page only, then shows the next one. Removed files go to {e(str(self.q))}.
If your photos sync to a cloud service such as Dropbox or OneDrive, they are removed there too.{note}""")
        if quar:
            body = f'<div class="skim">{body}</div>'
        after = "finish" if not quar and left <= PAGE else "go to next page"
        return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Photo review</title><style>
:root{{color-scheme:light dark}}h1 small{{font-size:13px;font-weight:400;color:#888}}body{{font:15px/1.5 system-ui;margin:0 auto;max-width:1200px;padding:1rem 1rem 6rem}}
nav a{{margin-right:1.5rem}}nav a[aria-current]{{font-weight:700;text-decoration:none;color:inherit}}
.g{{display:flex;flex-wrap:wrap;gap:14px;padding:14px 0;border-bottom:1px solid #8884}}
.g.bad{{outline:3px solid #e67e22}}figure{{margin:0;width:260px;font-size:12px;overflow-wrap:anywhere}}
label{{cursor:pointer;font-size:15px}}.ref b{{display:block;margin-top:4px}}.ref img{{border-color:#8888}}img,.no{{display:block;box-sizing:border-box;width:100%;height:200px;object-fit:contain;background:#8882;border:4px solid #27ae60}}
figure:has(:checked) img,figure:has(:checked) .no{{border-color:#c0392b;opacity:.6}}
footer{{position:fixed;inset:auto 0 0;padding:12px 1rem;background:Canvas;border-top:1px solid #8886;display:flex;gap:12px;justify-content:center;align-items:center}}
footer button{{font-size:16px;padding:8px 16px}}.cmp{{align-self:center;font-size:16px;padding:8px 16px}}footer span{{white-space:nowrap}}#msg{{white-space:normal}}{COMPARE_CSS}{QUARANTINE_CSS}</style><body class="{"q" if quar else ""}">
<h1>Photo review <small>photo-cull {cull.VERSION}</small></h1><nav>{tabs}</nav>
<p>{intro}</p>
{body}<footer><span id="msg" role="status"></span><span>{where}</span>{go}{undo}</footer>{COMPARE_HTML}<script>
const QUAR={json.dumps(quar)},WORDS=QUAR?['Leave','Put back']:['Keep','Remove'];
const $=(s,r=document)=>[...r.querySelectorAll(s)],msg=document.getElementById('msg'),go=document.getElementById('go'),undo=document.getElementById('undo');
const post=async(u,b)=>{{const r=await fetch(u,{{method:'POST',headers:{{'X-Token':{json.dumps(token)}}},body:JSON.stringify(b)}});const j=await r.json();if(!r.ok)throw Object.assign(Error(j.error),{{confirm:j.confirm}});return j}};
const ticked=()=>$('input:checked').map(x=>x.dataset.p);
const refresh=()=>{{const n=ticked().length,files=`${{n}} file${{n>1?'s':''}}`;
 if(go&&QUAR){{go.disabled=!n;go.textContent=n?`Put back ${{files}}`:'Put back'}}
 else if(go)go.textContent=n?`Remove ${{files}} and {after}`:'Keep all and {after}';
 if({json.dumps(kind in ("exact", "similar"))})$('.g').forEach(g=>g.classList.toggle('bad',!$('input:not(:checked)',g).length))}};
const act=async(u,b)=>{{$('footer button').forEach(x=>x.disabled=true);msg.textContent='Working…';
 try{{const r=await post(u,b);if(r.failed.length)alert(`Moved ${{r.moved}}. Could not move:\\n`+r.failed.join('\\n'));scrollTo(0,0);location.reload()}}
 catch(x){{if(x.confirm&&confirm(x.message))return act(u,{{...b,remove_all:true}});msg.textContent=x.confirm?'Nothing moved.':x.message;$('footer button').forEach(x=>x.disabled=false);refresh()}}}};
addEventListener('change',refresh);refresh();
if(go)go.onclick=()=>QUAR?act('/restore',{{ticked:ticked()}}):act('/move',{{keys:$('.g').map(g=>g.dataset.k),ticked:ticked()}});
if(go)document.getElementById('none').onclick=()=>{{$('input:checked').forEach(x=>x.checked=false);refresh()}};
if(undo)undo.onclick=()=>act('/undo',{{}});
$('.open').forEach(b=>b.onclick=()=>post('/open',{{path:b.dataset.p}}).catch(x=>msg.textContent=x.message));
{COMPARE_JS}</script></html>"""


def serve(review, port):
    token = secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body, ctype="application/json", **headers):
            body = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", headers.pop("cache", "no-store"))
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
            self.reply(206, body, ctype, Accept_Ranges="bytes", Content_Range=f"bytes {start}-{start + len(body) - 1}/{size}")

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
                return self.reply(200, review.page(kind, token, int(n) if n.isdecimal() else 0), "text/html; charset=utf-8")
            full = review.ids.get(path.removeprefix("/full/"))
            if full and path.startswith("/full/"):
                try:
                    return self.media(review.locate(full))
                except OSError:
                    return self.reply(404, {"error": "file is gone"})
            f = review.report / "thumbs" / path.rsplit("/", 1)[-1]
            if path.startswith("/thumbs/") and f.parent == review.report / "thumbs" and f.suffix == ".jpg" and f.is_file():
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
