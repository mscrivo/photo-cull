"""Moves, refusals and undo on throwaway files."""

import json
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import ImageFilter

import cull
from review import NothingLeft, Review, digest, serve
from test_cull import scene


def save_report(folder, metrics, groups=(), poor=None, live=None):
    """Write the report.json that cull.py would. `metrics` is {path: what was measured}."""
    folder.mkdir(exist_ok=True)
    files = {str(p): {**m, "bytes": Path(p).stat().st_size} for p, m in metrics.items()}
    report = {"files": files, "groups": list(groups), "poor": poor or {}, "live": live or {}}
    (folder / "report.json").write_text(json.dumps(report), "utf-8")


@contextmanager
def serving(review):
    """Run the review server. -> its address"""
    server = serve(review, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def test(tmp_path):
    t = tmp_path.resolve()
    src = t / "in"
    src.mkdir()
    P = {}
    for n in ("a", "a2", "s1", "s2", "bad"):
        p = src / f"{n}.jpg"
        p.write_bytes(n.encode() * 10)
        P[n] = str(p)

    def everything():
        return {p.name: p.read_bytes() for p in src.iterdir()}

    before = everything()
    exact = {"kind": "exact", "keep": P["a"], "rejects": [{"path": P["a2"], "why": "identical file"}]}
    unsure = {"path": P["s2"], "why": "similar shot", "unsure": True}
    similar = {"kind": "similar", "keep": P["s1"], "rejects": [unsure]}
    metrics = {p: {"w": 1, "h": 1} for p in P.values()}
    save_report(t / "rep", metrics, [exact, similar], {P["bad"]: ["blurry"]})

    def new():
        return Review(t / "rep", t / "q")

    r = new()
    key = {i["kind"]: i["key"] for i in r.items}

    assert r.page("exact", "t").count(" checked>") == 1 and r.page("similar", "t").count(" checked>") == 0
    with pytest.raises(NothingLeft):
        r.move([key["exact"]], [P["a"], P["a2"]])
    with pytest.raises(ValueError, match="out of date"):  # not on that page
        r.move([key["exact"]], [P["bad"]])
    assert everything() == before and not r.batches

    assert r.move([key["exact"]], [P["a"], P["a2"]], True)["moved"] == 2 and r.undo()["moved"] == 2
    assert everything() == before and not r.batches
    assert r.move([key["exact"]], [P["a2"]]) == {"moved": 1, "failed": []}
    assert not Path(P["a2"]).exists() and not r.pending("exact")
    assert r.move([key["similar"]], [P["s1"]])["moved"] == 1  # user preferred the other shot
    assert "Last page</" not in r.page("poor", "t") and "Last page (1 left)" in r.page("poor", "t")
    assert list(r.quarantined()) == [P["s1"], P["a2"]], "most recent first"
    with patch("review.SKIM", 1):
        newest, oldest = r.page("quarantine", "t"), r.page("quarantine", "t", 2)
    assert "s1.jpg" in newest and "n=2" in newest and "Newer" not in newest
    assert "a2.jpg" in oldest and "n=1" in oldest and "Older" not in oldest
    with pytest.raises(ValueError, match="out of date"):  # not in quarantine
        r.restore([P["bad"]])
    assert r.restore([P["a2"]]) == {"moved": 1, "failed": []} and Path(P["a2"]).exists()
    assert not r.pending("exact"), "a restored file was suggested again"
    assert list(r.quarantined()) == [P["s1"]]
    assert r.page("quarantine", "t").count("data-path=") == 2  # checkbox + Open
    r = new()  # progress survives a restart
    assert not r.pending("similar") and len(r.pending("poor")) == 1
    Path(P["s1"]).write_bytes(b"new file")  # undo must not overwrite
    assert r.undo()["failed"] and Path(P["s1"]).read_bytes() == b"new file" and len(r.batches) == 2
    Path(P["s1"]).unlink()
    assert r.undo()["moved"] == 1 and r.undo() == {"moved": 0, "failed": []}  # a2 was already put back
    assert everything() == before and r.pending("exact") and r.pending("similar")

    Path(P["bad"]).write_bytes(b"edited since scan")
    with pytest.raises(ValueError, match="changed since the scan"):
        r.move([key["poor"]], [P["bad"]])
    Path(P["bad"]).write_bytes(before["bad.jpg"])

    with open(P["a2"], "rb"):  # open elsewhere: must fail cleanly, leaving no stray copy
        res = r.move([key["exact"]], [P["a2"]])
    assert res["moved"] == 0 and res["failed"] and everything() == before
    assert not list((t / "q").rglob("*.jpg")) and r.undo() == {"moved": 0, "failed": []}

    thumb = cull.thumb_path(P["a"], t / "rep")
    thumb.parent.mkdir()
    thumb.write_bytes(b"small")
    with serving(r) as base:

        def get(path):
            return urllib.request.urlopen(base + path).read()

        def status(path, data=None, **headers):
            try:
                return urllib.request.urlopen(urllib.request.Request(base + path, data, headers)).status
            except urllib.error.HTTPError as e:
                e.close()
                return e.code

        assert status("/") == 200 and status("/?s=poor") == 200
        assert get("/full/" + digest(P["a"])) == before["a.jpg"]
        assert get(f"/thumbs/{thumb.name}") == b"small" and status(f"/thumbs/{digest(P['a2'])}.jpg") == 404
        # pictures still show once quarantined, also after a scan that no longer lists them
        r.move([key["exact"]], [P["a2"]])
        assert get("/full/" + digest(P["a2"])) == before["a2.jpg"]
        del metrics[P["a2"]]
        save_report(t / "rep", metrics, [similar], {P["bad"]: ["blurry"]})
        assert "a2.jpg" in new().page("quarantine", "t", 99)
        assert status("/?s=quarantine&n=5") == status("/?s=quarantine&n=x") == 200
        assert status("/full/nope") == status("/full/") == 404
        assert status("/full/" + digest(P["a"]), Host="evil.example") == 403
        assert status("/", Host="evil.example") == 403
        assert status("/move", b"{}") == 403, "accepted a POST without the token"
        assert status("/thumbs/..%2freport.json") == status("/thumbs/../report.json") == 404
        assert status("/web/review.js") == 200 and status("/web/../review.py") == status("/web/review.html") == 404
        with pytest.raises(OSError):  # two copies must not share a port
            serve(r, int(base.rsplit(":", 1)[1]))


def test_live_photo(tmp_path):
    t = tmp_path.resolve()
    src = t / "in"
    src.mkdir()
    photo, video = src / "a.heic", src / "a.mov"
    scene(1).save(photo)
    video.write_bytes(b"moving half")
    metrics = {photo: cull.analyze_photo(photo)}
    save_report(t / "rep", metrics, poor={str(photo): ["blurry"]}, live={str(photo): str(video)})
    r = Review(t / "rep", t / "q")
    key = [r.items[0]["key"]]

    def both():
        return (photo.exists(), video.exists())

    assert "Live Photo" in r.page("poor", "t")
    assert r.move(key, [str(photo)])["moved"] == 2 and both() == (False, False)
    assert list(r.quarantined()) == [str(photo)], "the video half is listed on its own"
    with serving(r) as base, urllib.request.urlopen(f"{base}/full/{digest(str(photo))}") as res:
        assert res.headers["Content-Type"] == "image/jpeg" and res.read(2) == b"\xff\xd8"
    assert r.restore([str(photo)])["moved"] == 2 and both() == (True, True)
    r.undo()
    r.move(key, [str(photo)])
    assert both() == (False, False) and r.undo()["moved"] == 2 and both() == (True, True)


def test_better_shot(tmp_path):
    t = tmp_path.resolve()
    src = t / "in"
    src.mkdir()
    (t / "rep" / "thumbs").mkdir(parents=True)

    def blur(im):
        return im.filter(ImageFilter.GaussianBlur(12))

    a, b = scene(1), scene(2)
    shots = {
        "10.00.00": blur(a.crop((60, 40, 1600, 1200))),
        "10.00.04": a,
        "10.00.08": b,  # retake, other scene
        "12.00.00": blur(b),
        "12.30.00": b,  # same scene, but half an hour later
    }
    P = {}
    for n, im in shots.items():
        P[n] = str(src / f"2020-01-01 {n}.jpg")
        im.save(P[n])
    M = {p: cull.analyze_photo(p) for p in P.values()}
    save_report(t / "rep", M, poor={p: w for p, m in M.items() if (w := cull.problems(m))})
    r = Review(t / "rep", t / "q")
    assert set(r.poor) == {P["10.00.00"], P["12.00.00"]}, r.poor
    assert r.better(P["10.00.00"]) == [(P["10.00.04"], 4.0)] and r.better(P["12.00.00"]) == []
    page = r.page("poor", "t")
    assert page.count(" checked>") == 1 and page.count('class="stays"') == 1 and "no better shot found" in page
    assert 'data-kind="poor"' in page and 'data-kind="quarantine"' in r.page("quarantine", "t")
    Path(P["10.00.04"]).unlink()  # the better shot is gone, so the blurry one is now the only one
    assert r.better(P["10.00.00"]) == [] and r.page("poor", "t").count(" checked>") == 0


def test_in_browser():
    """The template, script and styles fit together, and the security policy lets them load."""
    edge = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:  # Edge can hold on to its profile for a moment
        t = Path(t).resolve()
        (t / "in").mkdir()
        photo = t / "in" / "{{x}}&'.jpg"
        photo.write_bytes(b"x")
        save_report(t / "rep", {photo: {}}, poor={str(photo): ["very dark"]})
        r = Review(t / "rep", t / "q")
        with serving(r) as base:
            args = ["--headless=new", "--disable-gpu", f"--user-data-dir={t / 'profile'}", "--dump-dom"]
            edge_run = subprocess.run([edge, *args, f"{base}/?s=poor"], capture_output=True, timeout=60)
        dom = edge_run.stdout.decode("utf-8")
        assert '<button id="go">Keep all and finish</button>' in dom, dom
        assert "{{x}}&amp;'.jpg" in dom, "the file name was not shown as plain text"
