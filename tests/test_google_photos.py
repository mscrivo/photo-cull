import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import expect

from google_photos import to_trash


@pytest.fixture
def quarantine(tmp_path):
    """A quarantine beside a library, `lib`, that still has a copy of one of its files."""
    lib, q = tmp_path / "lib", tmp_path / "q"
    (lib / "2020").mkdir(parents=True)
    q.mkdir()
    (lib / "2020" / "kept.JPG").write_bytes(b"same")
    (lib / "other.jpg").write_bytes(b"diff")  # same size as below
    moves = []
    for n, data in {
        "dup.jpg": b"same",
        "blurry.jpg": b"blur",
        "blurry2.jpg": b"blur",
        "clip.mp4": b"video",
    }.items():
        (q / n).write_bytes(data)
        moves.append({"from": "x", "to": str(q / n)})
    moves.append({"from": "x", "to": str(q / "put-back.jpg")})  # logged, but no longer in quarantine
    (q / "log.json").write_text(json.dumps([{"moves": moves}]), "utf-8")
    return q


def test_kept_copies_are_left_out(tmp_path, quarantine):
    def sha(b):
        return base64.b64encode(hashlib.sha1(b).digest()).decode()

    assert to_trash(quarantine, tmp_path / "lib") == (sorted([sha(b"blur"), sha(b"video")]), 1)


def test_empty_library(tmp_path, quarantine):
    (tmp_path / "empty").mkdir()
    with pytest.raises(SystemExit, match="No photos found"):
        to_trash(quarantine, tmp_path / "empty")


def test_script_template():
    js = (Path(__file__).parent.parent / "src" / "google_photos.js").read_text("utf-8")
    assert js.count("/*HASHES*/") == 1 and js.isascii()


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
