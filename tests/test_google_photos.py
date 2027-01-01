import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import expect

from google_photos import prepare
from review import Review
from test_review import Library, serving


def sha(data):
    return base64.b64encode(hashlib.sha1(data).digest()).decode()


@pytest.fixture
def quarantined(tmp_path):
    """What is in quarantine, beside a library, `lib`, that still has a copy of one of its files."""
    lib, q = tmp_path / "lib", tmp_path / "q"
    (lib / "2020").mkdir(parents=True)
    q.mkdir()
    (lib / "2020" / "kept.JPG").write_bytes(b"same")
    (lib / "other.jpg").write_bytes(b"diff")  # same size as below
    files = {"dup.jpg": b"same", "blurry.jpg": b"blur", "blurry2.jpg": b"blur", "clip.mp4": b"video"}
    for n, data in files.items():
        (q / n).write_bytes(data)
    return [(str(lib / n), str(q / n)) for n in files]


def test_kept_copies_are_left_out(tmp_path, quarantined):
    res = prepare(quarantined, [tmp_path / "lib"])
    assert (res["files"], res["kept"], res["elsewhere"]) == (2, 1, 0)
    assert sha(b"blur") in res["script"] and sha(b"video") in res["script"] and sha(b"same") not in res["script"]


def test_other_folders_are_left_out(tmp_path, quarantined):
    """There is no telling whether a copy was kept in a folder that is not checked."""
    (tmp_path / "q" / "trip.jpg").write_bytes(b"trip")
    res = prepare(
        [*quarantined, (str(tmp_path / "lib2" / "trip.jpg"), str(tmp_path / "q" / "trip.jpg"))], [tmp_path / "lib"]
    )
    assert (res["files"], res["elsewhere"]) == (2, 1) and sha(b"trip") not in res["script"]


def test_missing_library(tmp_path, quarantined):
    with pytest.raises(ValueError, match="No photos found"):  # even if another folder is fine
        prepare(quarantined, [tmp_path / "lib", tmp_path / "unplugged"])


def test_script_template():
    js = (Path(__file__).parent.parent / "src" / "google_photos.js").read_text("utf-8")
    assert js.count("/*HASHES*/") == 1


class FakeGoogle:
    """Answers the panel's requests like Google Photos does. Nothing reaches the network."""

    PAGE = "<script>WIZ_global_data = {SNlM0e: 'token', FdrFJe: '1', cfb2h: 'b', eptZe: '/_/PhotosUi/'}</script>"

    def __init__(self, library):
        self.library, self.trash = library, []

    def answer(self, name, data):
        if name == "swbisb":  # look up fingerprints; also sends one nobody asked for
            return [[[h, [None, None, 0, self.library[h]]] for h in [*data[0], "stranger"] if h in self.library]]
        if name == "zy0IHe":  # list the trash, one item per page
            n = data[0] or 0
            return [
                [[None, None, None, key] for key in self.trash[n : n + 1]],
                n + 1 if n + 1 < len(self.trash) else None,
            ]
        _, action, keys, _ = data
        assert name == "XwAOJf" and action in (1, 3)
        self.trash = [k for k in self.trash if k not in keys] + (keys if action == 1 else [])
        return []

    def handle(self, route):
        if route.request.method != "POST":
            return route.fulfill(content_type="text/html", body=self.PAGE)
        ((name, data, *_),) = json.loads(parse_qs(route.request.post_data)["f.req"][0])[0]
        answer = json.dumps([["wrb.fr", name, json.dumps(self.answer(name, json.loads(data)))]])
        route.fulfill(body=f")]}}'\n\n99\n{answer}\n")


def test_panel(browser):
    """Click through the panel: look up, try 10, trash the rest, put everything back."""
    wanted = [f"hash{n}" for n in range(12)]
    google = FakeGoogle({h: f"key-{h}" for h in [*wanted, "stranger"]})
    script = (Path(__file__).parent.parent / "src" / "google_photos.js").read_text("utf-8")
    page = browser.new_page()
    page.route("**/*", google.handle)
    page.add_init_script("const later = setTimeout; window.setTimeout = (f) => later(f, 0)")  # skip the pauses
    page.goto("https://photos.google.com/")
    page.add_script_tag(content=script.replace("/*HASHES*/", json.dumps([*wanted, "missing"])[1:-1]))
    status = page.locator("#photo-cull-status")

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    expect(button("Trash 10")).to_be_disabled()
    button("Check").click()
    expect(status).to_contain_text("13 files looked up. 12 are in your library, 0 already in the trash, 1 not found.")
    expect(button("Trash all")).to_be_disabled()  # only after a trial of 10
    assert google.trash == []

    page.once("dialog", lambda d: d.dismiss())
    button("Trash 10").click()
    expect(button("Trash 10")).to_be_enabled()
    assert google.trash == []
    page.once("dialog", lambda d: d.accept())
    button("Trash 10").click()
    expect(status).to_contain_text("10 of 10 confirmed in the trash. 2 left to do.")
    page.once("dialog", lambda d: d.accept())
    button("Trash all").click()
    expect(status).to_contain_text("2 of 2 confirmed in the trash. 0 left to do.")
    assert sorted(google.trash) == sorted(f"key-{h}" for h in wanted)  # and not the stranger

    page.once("dialog", lambda d: d.accept())
    button("Put back").click()
    expect(status).to_have_text("Restored 12 items.")
    assert google.trash == []


def test_from_the_review_page(tmp_path, browser):
    """The button copies a script that works, and opens the page to paste it in."""
    library = Library(tmp_path.resolve())
    removed = library.before["a2.jpg"]
    google = FakeGoogle({sha(removed): "key"})
    review = library.review()
    review.move([library.key["exact"]], [library.paths["a2"]])
    with serving(review) as base:
        context = browser.new_context()
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
        context.route("https://photos.google.com/**", google.handle)
        page = context.new_page()
        page.set_default_timeout(10_000)
        page.goto(f"{base}/?s=quarantine")
        page.get_by_role("button", name="Also remove from Google Photos").click()
        expect(page.locator("#google-status")).to_have_text("Files to look for: 1.")
        with context.expect_page() as opened:
            page.get_by_role("button", name="Copy script and open Google Photos").click()
        script = page.evaluate("navigator.clipboard.readText()")
        photos = opened.value
        photos.wait_for_url("https://photos.google.com/")
        photos.add_script_tag(content=script)
        photos.get_by_role("button", name="Check", exact=True).click()
        expect(photos.locator("#photo-cull-status")).to_contain_text("1 files looked up. 1 are in your library")
        assert google.trash == []

        review.restore([library.paths["a2"]])  # puts a copy back, which the next script has to protect
        review.move([library.key["similar"]], [library.paths["s1"]])
        page.reload()
        page.get_by_role("button", name="Also remove from Google Photos").click()
        expect(page.locator("#google-status")).to_have_text("Files to look for: 1.")
        assert sha(removed) not in review.google_photos()["script"]
        context.close()


def test_report_from_an_older_version(tmp_path):
    library = Library(tmp_path.resolve())
    file = library.folder / "rep" / "report.json"
    report = json.loads(file.read_text("utf-8"))
    del report["folders"]
    file.write_text(json.dumps(report), "utf-8")
    with pytest.raises(ValueError, match="Scan again"):
        Review(library.folder / "rep", library.folder / "q").google_photos()
