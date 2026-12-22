import socket
import tkinter
from pathlib import Path
from unittest.mock import patch

import pytest

import app


def exits(*argv):
    try:
        app.main([str(a) for a in argv])
    except SystemExit as e:
        return str(e.code)


@pytest.fixture
def home(tmp_path):
    """A home folder with photos in it, which the app uses instead of the real one."""
    home = tmp_path.resolve()
    docs = home / "Documents"
    rep, q = docs / "photo-cull-report", docs / "photo-cull-quarantine"
    (home / "Photos").mkdir()
    q.mkdir(parents=True)
    with (
        patch.multiple(app, DOCS=docs, REPORT=rep, QUARANTINE=q, LAST=rep / "last-folder.txt"),
        patch.object(Path, "home", lambda: home),
        patch.object(app, "pick_apart", lambda: app.pick()),  # the patches don't reach another process
    ):
        yield home


@pytest.fixture
def ran(home):
    """The steps that were run, in order. None of them does anything here."""
    ran = []
    with (
        patch.object(app.organize, "main", lambda a: ran.append("sort")),
        patch.object(app.cull, "main", lambda a: ran.append("scan")),
        patch.object(app.review, "main", lambda a: ran.append("review")),
    ):
        yield ran


def test_unusable_folders(home, ran):
    assert "not a folder" in exits(home / "nope", "--port", 1)
    assert "own folders in" in exits(home, "--port", 1) and "own folders in" in exits(app.DOCS, "--port", 1)
    assert "own folders." in exits(app.QUARANTINE, "--port", 1)
    library = home / "Photos" / "Photos Library.photoslibrary" / "originals"
    library.mkdir(parents=True)
    assert "Apple Photos" in exits(library, "--port", 1) and "Apple Photos" in exits(library.parent, "--port", 1)
    assert not ran


def test_already_open(home, ran):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert "already open" in exits(home / "Photos", "--port", busy.getsockname()[1]) and not ran


def test_picker_asks_again(home):
    answers = iter([str(app.DOCS), str(home / "Photos")])  # a folder that can't be used, then a good one
    with (
        patch("tkinter.filedialog.askdirectory", lambda **k: next(answers)),
        patch("tkinter.messagebox.showerror") as complaint,
    ):
        assert app.pick() == home / "Photos" and complaint.call_count == 1


def test_picker_cancelled(ran):
    with patch("tkinter.filedialog.askdirectory", lambda **k: ""):
        assert exits("--port", 1) == "No folder chosen." and not ran


def test_no_screen(ran):
    with patch("tkinter.Tk", side_effect=tkinter.TclError("no display")):
        assert "Add the folder to the command" in exits("--port", 1) and not ran


def test_runs_every_step(home, ran):
    photos = home / "Photos"
    assert app.start_folder() == home
    app.main([str(photos), "--port", "1"])
    assert ran == ["scan", "review"] and app.start_folder() == photos


def test_sorts_before_the_scan(home, ran):
    # what 0.6.0 left behind has to be read before anything is moved or scanned
    with patch.object(app.review, "adopt_log", lambda *a: ran.append("adopt")):
        app.main([str(home / "Photos"), "--port", "1", "--sort-by-year"])
    assert ran == ["adopt", "sort", "scan", "review"]


def test_launcher_line_endings():
    cmd = (Path(__file__).parent.parent / "photo-cull.cmd").read_bytes()  # cmd can lose its place in files without CRLF
    assert cmd.count(b"\r\n") == cmd.count(b"\n") > 0
