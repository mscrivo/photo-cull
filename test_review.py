"""Moves, refusals and undo on throwaway files."""

import json
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

from PIL import ImageFilter

import cull
from review import Review, digest, serve
from test_cull import scene


def refused(f, *a):
    try:
        f(*a)
    except ValueError:
        return True


def test():
    with tempfile.TemporaryDirectory() as t:
        t = Path(t).resolve()
        src = t / "in"
        src.mkdir()
        (t / "rep").mkdir()
        P = {}
        for n in ("a", "a2", "s1", "s2", "bad"):
            p = src / f"{n}.jpg"
            p.write_bytes(n.encode() * 10)
            P[n] = str(p)

        def everything():
            return {p.name: p.read_bytes() for p in src.iterdir()}

        before = everything()
        (t / "rep" / "report.json").write_text(
            json.dumps(
                {
                    "files": {p: {"w": 1, "h": 1, "bytes": Path(p).stat().st_size} for p in P.values()},
                    "groups": [
                        {"kind": "exact", "keep": P["a"], "rejects": [{"path": P["a2"], "why": "identical file"}]},
                        {
                            "kind": "similar",
                            "keep": P["s1"],
                            "rejects": [{"path": P["s2"], "why": "similar shot", "unsure": True}],
                        },
                    ],
                    "poor": {P["bad"]: ["blurry"]},
                }
            ),
            "utf-8",
        )

        def new():
            return Review(t / "rep", t / "q")

        r = new()
        key = {i["kind"]: i["key"] for i in r.items}

        assert r.page("exact", "t").count(" checked>") == 1 and r.page("similar", "t").count(" checked>") == 0
        assert refused(r.move, [key["exact"]], [P["a"], P["a2"]]), "removed every copy without confirmation"
        assert refused(r.move, [key["exact"]], [P["bad"]]), "allowed a file that is not on the page"
        assert everything() == before and not r.batches

        assert r.move([key["exact"]], [P["a"], P["a2"]], True)["moved"] == 2 and r.undo()["moved"] == 2
        assert everything() == before and not r.batches
        assert r.move([key["exact"]], [P["a2"]]) == {"moved": 1, "failed": []}
        assert not Path(P["a2"]).exists() and not r.pending("exact")
        assert r.move([key["similar"]], [P["s1"]])["moved"] == 1  # user preferred the other shot
        assert "Last page</" not in r.page("poor", "t") and "Last page (1 left)" in r.page("poor", "t")
        assert list(r.quarantined()) == [P["s1"], P["a2"]], "most recent first"
        assert refused(r.restore, [P["bad"]]), "restored a file that is not in quarantine"
        assert r.restore([P["a2"]]) == {"moved": 1, "failed": []} and Path(P["a2"]).exists()
        assert not r.pending("exact"), "a restored file was suggested again"
        assert r.page("quarantine", "t").count("data-path=") == 2 and list(r.quarantined()) == [
            P["s1"]
        ]  # checkbox + Open
        r = new()  # progress survives a restart
        assert not r.pending("similar") and len(r.pending("poor")) == 1
        Path(P["s1"]).write_bytes(b"new file")  # undo must not overwrite
        assert r.undo()["failed"] and Path(P["s1"]).read_bytes() == b"new file" and len(r.batches) == 2
        Path(P["s1"]).unlink()
        assert r.undo()["moved"] == 1 and r.undo() == {"moved": 0, "failed": []}  # a2 was already put back
        assert everything() == before and r.pending("exact") and r.pending("similar")

        Path(P["bad"]).write_bytes(b"edited since scan")
        assert refused(r.move, [key["poor"]], [P["bad"]]), "moved a file that changed since the scan"
        Path(P["bad"]).write_bytes(before["bad.jpg"])

        with open(P["a2"], "rb"):  # open elsewhere: must fail cleanly, leaving no stray copy
            res = r.move([key["exact"]], [P["a2"]])
        assert res["moved"] == 0 and res["failed"] and everything() == before
        assert not [p for p in (t / "q").rglob("*.jpg")] and r.undo() == {"moved": 0, "failed": []}

        s = serve(r, 0)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{s.server_port}"

        def status(path, data=None, **h):
            try:
                return urllib.request.urlopen(urllib.request.Request(base + path, data, h)).status
            except urllib.error.HTTPError as e:
                return e.code

        assert status("/") == 200 and status("/?s=poor") == 200
        assert urllib.request.urlopen(base + "/full/" + digest(P["a"])).read() == before["a.jpg"]
        r.move(
            [key["exact"]], [P["a2"]]
        )  # pictures still show once quarantined, also after a scan that no longer lists them
        assert urllib.request.urlopen(base + "/full/" + digest(P["a2"])).read() == before["a2.jpg"]
        rep = t / "rep" / "report.json"
        data = json.loads(rep.read_text("utf-8"))
        del data["files"][P["a2"]]
        data["groups"] = data["groups"][1:]
        rep.write_text(json.dumps(data), "utf-8")
        assert "a2.jpg" in new().page("quarantine", "t", 99)
        assert status("/?s=quarantine&n=5") == status("/?s=quarantine&n=x") == 200
        assert (
            status("/full/nope") == status("/full/") == 404
            and status("/full/" + digest(P["a"]), Host="evil.example") == 403
        )
        assert status("/", Host="evil.example") == 403
        assert status("/move", b"{}") == 403, "accepted a POST without the token"
        assert status("/thumbs/..%2freport.json") == status("/thumbs/../report.json") == 404
        try:
            serve(r, s.server_port)
            raise AssertionError("two copies can share a port")
        except OSError:
            pass
        s.shutdown()
        s.server_close()


def test_live_photo():
    with tempfile.TemporaryDirectory() as t:
        t = Path(t).resolve()
        src = t / "in"
        src.mkdir()
        (t / "rep").mkdir()
        photo, video = src / "a.heic", src / "a.mov"
        scene(1).save(photo)
        video.write_bytes(b"moving half")
        (t / "rep" / "report.json").write_text(
            json.dumps(
                {
                    "groups": [],
                    "poor": {str(photo): ["blurry"]},
                    "live": {str(photo): str(video)},
                    "files": {str(photo): {**cull.analyze_photo(photo), "bytes": photo.stat().st_size}},
                }
            ),
            "utf-8",
        )
        r = Review(t / "rep", t / "q")
        key = [r.items[0]["key"]]

        def both():
            return (photo.exists(), video.exists())

        assert "Live Photo" in r.page("poor", "t")
        assert r.move(key, [str(photo)])["moved"] == 2 and both() == (False, False)
        assert list(r.quarantined()) == [str(photo)], "the video half is listed on its own"
        s = serve(r, 0)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        res = urllib.request.urlopen(f"http://127.0.0.1:{s.server_port}/full/{digest(str(photo))}")
        assert res.headers["Content-Type"] == "image/jpeg" and res.read(2) == b"\xff\xd8"
        s.shutdown()
        s.server_close()
        assert r.restore([str(photo)])["moved"] == 2 and both() == (True, True)
        r.undo()
        r.move(key, [str(photo)])
        assert both() == (False, False) and r.undo()["moved"] == 2 and both() == (True, True)


def test_better_shot():
    with tempfile.TemporaryDirectory() as t:
        t = Path(t).resolve()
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
            "12.30.00": b,
        }  # same scene, but half an hour later
        P = {}
        for n, im in shots.items():
            P[n] = str(src / f"2020-01-01 {n}.jpg")
            im.save(P[n])
        M = {p: cull.analyze_photo(p) for p in P.values()}
        (t / "rep" / "report.json").write_text(
            json.dumps(
                {
                    "files": {p: {**m, "bytes": Path(p).stat().st_size} for p, m in M.items()},
                    "groups": [],
                    "poor": {p: w for p, m in M.items() if (w := cull.problems(m))},
                }
            ),
            "utf-8",
        )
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
        (t / "rep").mkdir()
        (t / "in").mkdir()
        photo = t / "in" / "{{x}}&'.jpg"
        photo.write_bytes(b"x")
        report = {"files": {str(photo): {"bytes": 1}}, "groups": [], "poor": {str(photo): ["very dark"]}}
        (t / "rep" / "report.json").write_text(json.dumps(report), "utf-8")
        r = Review(t / "rep", t / "q")
        s = serve(r, 0)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{s.server_port}/?s=poor"
        args = ["--headless=new", "--disable-gpu", f"--user-data-dir={t / 'profile'}", "--dump-dom", url]
        dom = subprocess.run([edge, *args], capture_output=True, timeout=60).stdout.decode("utf-8")
        s.shutdown()
        s.server_close()
        assert '<button id="go">Keep all and finish</button>' in dom, dom
        assert "{{x}}&amp;'.jpg" in dom, "the file name was not shown as plain text"
