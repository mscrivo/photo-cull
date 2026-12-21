"""What is remembered between runs."""

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import cull
from database import VERSION, Database
from review import Review, adopt_log
from test_cull import scene
from test_review import save_report


def names(items):
    return [sorted(Path(p).name for p in i["paths"]) for i in items]


def test_schema_version(tmp_path):
    database = Database(tmp_path)
    database.add_choices(
        [("1", "exact", "g", p, "same", True) for p in "ab"] + [("1", "similar", "h", "a", "same", True)]
    )
    assert database.kept() == {"exact": {"same": {("1", "g"): 2}}, "similar": {"same": {("1", "h"): 1}}}
    with closing(sqlite3.connect(database.file)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
        db.execute(f"PRAGMA user_version = {VERSION + 1}")
    with pytest.raises(SystemExit, match="newer photo-cull"):
        database.kept()


def test_rescans(tmp_path):
    """Real scans, with the library changing in between."""
    t = tmp_path.resolve()
    d = t / "in"
    d.mkdir()
    for n, quality in (("a", 90), ("b", 80), ("c", 70)):
        scene(1).save(d / f"{n}.jpg", quality=quality)
    shutil.copy2(d / "a.jpg", d / "a copy.jpg")
    scene(2).point(lambda v: v // 12).save(d / "dark.jpg")

    def scan():
        cull.main([str(d), "-o", str(t / "rep")])
        return Review(t / "rep", t / "q")

    def waiting(r):
        return [names(r.pending(kind)) for kind in ("exact", "similar", "poor")]

    def answer(r, kind, *remove):
        (item,) = r.pending(kind)
        assert r.move([item["key"]], [str(d / n) for n in remove])["moved"] == len(remove)

    r = scan()
    assert waiting(r) == [[["a copy.jpg", "a.jpg"]], [["a.jpg", "b.jpg", "c.jpg"]], [["dark.jpg"]]]
    answer(r, "exact")
    answer(r, "poor")
    answer(r, "similar", "b.jpg")
    assert waiting(r) == [[], [], []] and "in an earlier review" not in r.page("similar", "t")

    r = scan()  # one was removed and the others kept, so this is no longer the same group
    assert waiting(r) == [[], [], []]
    page = r.page("similar", "t")
    assert "1 more is not shown" in page and "Nothing left" in page

    (d / "2020").mkdir()
    for p in list(d.glob("*.jpg")):
        p.rename(d / "2020" / f"IMG {p.name}")
    shutil.rmtree(t / "q")  # emptied, as the README says to
    assert waiting(scan()) == [[], [], []]

    # new files bring their group back, but what was kept doesn't start ticked
    shutil.copy2(d / "2020" / "IMG a.jpg", d / "again.jpg")
    scene(1).save(d / "new.jpg", quality=60)
    r = scan()
    assert waiting(r) == [
        [["IMG a copy.jpg", "IMG a.jpg", "again.jpg"]],
        [["IMG a.jpg", "IMG c.jpg", "new.jpg"]],
        [],
    ]
    (group,) = r.review_page("similar", r.pending("similar"))["groups"]
    figures = {Path(f["path"]).name: f for f in group["figures"]}
    assert [n for n, f in figures.items() if f["ticked"]] == ["new.jpg"], figures
    assert figures["IMG c.jpg"]["label"] == "similar shot | you kept it before"

    answer(r, "similar", "new.jpg")
    assert not r.pending("similar") and r.undo()["moved"] == 1 and len(r.pending("similar")) == 1
    answer(r, "similar", "new.jpg")
    r = scan()
    assert not r.pending("similar")
    assert r.restore([str(d / "new.jpg")])["moved"] == 1
    assert not scan().pending("similar"), "a file that was put back is suggested again"

    (t / "rep" / "photo-cull.db").unlink()  # how to start over
    assert [len(w) for w in waiting(scan())] == [1, 1, 1]


def test_kept_apart(tmp_path):
    """Photos kept from different groups were never compared, such as when their folders were scanned one by one."""
    t = tmp_path.resolve()
    P = {n: t / "in" / f"{n}.jpg" for n in "abcde"}
    P["a"].parent.mkdir()
    for n, p in P.items():
        p.write_bytes(n.encode())

    def scan(*groups):
        """Each group is the names of similar photos, the suggested keeper first."""
        save_report(
            t / "rep",
            {p: {"w": 1, "h": 1} for p in P.values() if p.exists()},
            [
                {"kind": "similar", "keep": str(P[g[0]]), "rejects": [{"path": str(P[n]), "why": "w"} for n in g[1:]]}
                for g in groups
            ],
        )
        return Review(t / "rep", t / "q")

    def answer(r, *remove):
        r.move([i["key"] for i in r.pending("similar")], [str(P[n]) for n in remove])

    answer(scan("ab"), "b")
    answer(scan("cde"), "e")
    assert not scan("cd").pending("similar"), "kept together, so already compared"
    r = scan("acd")
    assert names(r.pending("similar")) == [["a.jpg", "c.jpg", "d.jpg"]]
    (group,) = r.review_page("similar", r.pending("similar"))["groups"]
    assert not any(f["ticked"] for f in group["figures"]), "all of them were kept before"
    answer(r)
    assert not scan("acd").pending("similar") and not scan("ad").pending("similar")


def test_log_from_0_6_0(tmp_path):
    """The log used to hold what was reviewed, as ids that only match the report they were made from."""
    t = tmp_path.resolve()
    paths = [t / "in" / f"{n}.jpg" for n in "abcdef"]
    paths[0].parent.mkdir()
    for p in paths:
        p.write_bytes(p.name.encode())
    a, b, c, d, e, f = map(str, paths)

    def group(keep, *rejects):
        return {"kind": "similar", "keep": keep, "rejects": [{"path": p, "why": "similar shot"} for p in rejects]}

    def review(*groups):
        save_report(t / "rep", {p: {"w": 1, "h": 1} for p in paths if p.exists()}, groups)
        return Review(t / "rep", t / "q")

    r = review(group(a, b, c), group(d, e), group(e, f))
    first, second, _ = [i["key"] for i in r.items]
    moved = t / "q" / "1" / "b.jpg"
    moved.parent.mkdir()
    Path(b).rename(moved)
    log = [{"id": "1", "reviewed": [first, second, "another folder's"], "moves": [{"from": b, "to": str(moved)}]}]
    (t / "q" / "log.json").write_text(json.dumps(log), "utf-8")

    adopt_log(t / "rep", t / "q")
    r = Review(t / "rep", t / "q")
    assert names(r.pending("similar")) == [["e.jpg", "f.jpg"]]
    assert r.batches[0]["reviewed"] == ["another folder's"], "kept for when that folder is scanned again"
    r = review(group(a, c), group(d, e), group(e, f))
    assert names(r.pending("similar")) == [["e.jpg", "f.jpg"]]
    assert r.undo()["moved"] == 1 and len(r.pending("similar")) == 3
