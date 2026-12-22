"""Moves, refusals and undo on throwaway files."""

import json
import re
import sys
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import ImageFilter
from playwright.sync_api import expect

import cull
from review import NothingLeft, Review, digest, serve, sync_note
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

    if sys.platform == "win32":  # other systems can move a file that is in use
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
        with patch("review.open_file") as opened:
            ask = json.dumps({"path": P["a2"]}).encode()
            (token,) = re.findall(r'data-token="([^"]+)"', get("/").decode())
            assert status("/open", ask) == 403 and not opened.called
            assert status("/open", ask, **{"X-Token": token}) == 200
        opened.assert_called_once_with(r.quarantined()[P["a2"]])  # where it is now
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


def test_poor_video(tmp_path):
    """Nobody looked for a better video, so the user has to choose to remove it."""
    t = tmp_path.resolve()
    short, broken = t / "in" / "short.mp4", t / "in" / "broken.mp4"
    short.parent.mkdir()
    for p in (short, broken):
        p.write_bytes(b"video")
    metrics = {short: {"w": 1, "h": 1, "duration": 1.5}, broken: {"error": "unreadable"}}
    save_report(t / "rep", metrics, poor={str(short): ["very short (1.5s)"], str(broken): ["damaged or unreadable"]})
    page = Review(t / "rep", t / "q").page("poor", "t")
    assert page.count('type="checkbox"') == 2 and " checked>" not in page
    assert "better shot found" not in page, "it says that it looked for a better video"


def test_in_browser(tmp_path, browser):
    """Click through the page, and check what happens to the files."""
    t = tmp_path.resolve()
    src = t / "in"
    src.mkdir()
    a, b, poor = src / "a.jpg", src / "b.jpg", src / "{{x}}&'.jpg"
    for n, p in enumerate((a, b, poor)):
        scene(n).resize((400, 300)).save(p)
    group = {"kind": "exact", "keep": str(a), "rejects": [{"path": str(b), "why": "identical file"}]}
    save_report(t / "rep", {p: {"w": 400, "h": 300} for p in (a, b, poor)}, [group], {str(poor): ["very dark"]})
    cull.thumb_path(str(a), t / "rep").parent.mkdir()
    for p in (a, b, poor):
        cull.thumb(str(p), t / "rep")

    def there():
        return (a.exists(), b.exists())

    with serving(Review(t / "rep", t / "q")) as base:
        page = browser.new_page()
        page.set_default_timeout(10_000)
        problems = []
        page.on("pageerror", lambda e: problems.append(str(e)))

        def logged(m):
            if m.type == "error" and not m.location["url"].endswith("/favicon.ico"):  # there is no tab icon
                problems.append(m.text)

        page.on("console", logged)
        go, boxes, message = page.locator("#go"), page.locator("main input"), page.locator("#message")

        page.goto(f"{base}/?s=poor")
        expect(page.locator("figure")).to_contain_text("{{x}}&'.jpg")  # file names are shown as plain text
        expect(go).to_have_text("Keep all and finish")  # there is no better shot

        page.goto(f"{base}/?s=exact")
        expect(go).to_have_text("Remove 1 file and finish")
        page.locator("figure img").first.click()
        expect(page.get_by_role("checkbox", name="Remove a.jpg", exact=True)).to_be_checked()  # for screen readers
        expect(page.get_by_role("button", name="Open a.jpg", exact=True)).to_be_visible()
        expect(go).to_have_text("Remove 2 files and finish")
        page.once("dialog", lambda d: d.dismiss())  # "Remove every photo in them?"
        go.click()
        expect(message).to_have_text("Nothing moved.")
        assert there() == (True, True)
        assert len(problems) == 1 and "409" in problems.pop()  # the browser logs the server's refusal

        page.locator(".compare").click()  # the full-screen viewer, working the same checkboxes
        cells = page.locator("#grid .cell button")
        expect(cells).to_have_text(["1: Remove", "2: Remove"])
        expect(page.locator("#position")).to_have_text("1 of 1 - removing all of them")
        page.keyboard.press("1")
        expect(cells).to_have_text(["1: Keep", "2: Remove"])
        expect(page.locator("#position")).to_have_text("1 of 1")
        picture = page.locator("#grid img").first
        expect(picture).to_have_js_property("naturalWidth", 400)  # full size, not the thumbnail
        picture.click()
        expect(picture).to_have_css("transform", "matrix(4, 0, 0, 4, 0, 0)")
        page.keyboard.press("Escape")
        expect(page.locator("#viewer")).to_be_hidden()
        expect(boxes.first).not_to_be_checked()

        go.click()
        expect(page.locator("main")).to_have_text("Nothing left to review here.")
        assert there() == (True, False)
        page.locator("#undo").click()
        expect(boxes).to_have_count(2)
        assert there() == (True, True)

        page.locator("figure img").first.click()
        page.once("dialog", lambda d: d.accept())
        go.click()
        expect(page.locator("main")).to_have_text("Nothing left to review here.")
        assert there() == (False, False)
        assert len(problems) == 1 and "409" in problems.pop()

        page.get_by_role("link", name="Quarantine (2)").click()
        expect(go).to_be_disabled()
        page.locator("figure", has_text="b.jpg").locator("img").click()
        expect(go).to_have_text("Put back 1 file")
        go.click()
        expect(page.locator("figure")).to_have_count(1)
        assert there() == (False, True) and not problems, problems


def test_ticks_are_remembered(tmp_path, browser):
    """Changed ticks survive leaving the page, until they are sent or photo-cull is started again."""
    t = tmp_path.resolve()
    src = t / "in"
    src.mkdir()
    a, b, c, d = paths = [str(src / f"{n}.jpg") for n in "abcd"]
    for n, p in enumerate(paths):
        scene(n).resize((40, 30)).save(p)
    groups = [
        {"kind": "exact", "keep": a, "rejects": [{"path": b, "why": "identical file"}]},
        {"kind": "similar", "keep": c, "rejects": [{"path": d, "why": "similar shot"}]},
    ]
    save_report(t / "rep", {p: {"w": 40, "h": 30} for p in paths}, groups, {c: ["blurry"]})
    page = browser.new_page()
    page.set_default_timeout(10_000)
    boxes, go = page.locator("main input"), page.locator("#go")

    def ticks():
        return boxes.evaluate_all("all => all.map((box) => box.checked)")

    def tab(name):
        page.get_by_role("link", name=name).click()
        expect(page.locator("nav [aria-current]")).to_contain_text(name)

    with serving(Review(t / "rep", t / "q")) as base:
        page.goto(f"{base}/?s=similar")
        assert ticks() == [False, True]
        page.locator("#untick").click()
        page.locator(".compare").click()
        page.keyboard.press("1")  # ticks the keeper
        page.keyboard.press("Escape")
        assert ticks() == [True, False]
        tab("Poor quality")
        assert ticks() == [False], "the same photo on another tab was ticked too"
        tab("Exact duplicates")
        assert ticks() == [False, True]
        go.click()
        expect(page.locator("main")).to_have_text("Nothing left to review here.")
        tab("Similar shots")
        assert ticks() == [True, False], "sending another tab lost these"
        page.locator("#undo").click()
        expect(page.get_by_role("link", name="Exact duplicates (1)")).to_be_visible()
        assert ticks() == [True, False], "undo lost these"
        expect(go).to_have_text("Remove 1 file and finish")
        go.click()
        expect(page.locator("main")).to_have_text("Nothing left to review here.")
        assert not Path(c).exists() and Path(d).exists()
        page.locator("#undo").click()
        expect(boxes).to_have_count(2)
        assert ticks() == [False, True], "ticks that were sent came back"
        page.locator("#untick").click()
        page.reload()
        assert ticks() == [False, False]
        old = page.evaluate("sessionStorage.getItem('photo-cull-changed')")

    with serving(Review(t / "rep", t / "q")) as base:  # started again: only the new suggestions count
        page.goto(f"{base}/?s=similar")
        page.evaluate("old => sessionStorage.setItem('photo-cull-changed', old)", old)
        page.reload()
        assert ticks() == [False, True]


def test_sync_note(tmp_path):
    home = tmp_path.resolve()
    with patch.object(Path, "home", lambda: home):
        for folder, service in {
            "OneDrive - Work/Documents": "OneDrive",
            "Dropbox (Personal)": "Dropbox",
            "Library/CloudStorage/GoogleDrive-me/My Drive": "Google Drive",
            "Library/Mobile Documents/com~apple~CloudDocs/Documents": "iCloud",
        }.items():
            assert f"sync to {service}," in sync_note(home / folder / "photo-cull-quarantine")
        documents = home / "Documents" / "photo-cull-quarantine"
        with patch("sys.platform", "win32"):
            assert sync_note(documents) == ""
        with patch("sys.platform", "darwin"):
            assert sync_note(documents).startswith("If iCloud syncs") and sync_note(home / "Pictures") == ""
