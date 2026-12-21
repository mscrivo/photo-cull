import socket
import tkinter
from pathlib import Path
from unittest.mock import patch

import app


def exits(*argv):
    try:
        app.main([str(a) for a in argv])
    except SystemExit as e:
        return str(e.code)


def test(tmp_path):
    home = tmp_path.resolve()
    photos = home / "Photos"
    photos.mkdir()
    docs = home / "Documents"
    rep, q = docs / "photo-cull-report", docs / "photo-cull-quarantine"
    q.mkdir(parents=True)
    ran = []
    with (
        patch.multiple(app, DOCS=docs, REPORT=rep, QUARANTINE=q, LAST=rep / "last-folder.txt"),
        patch.object(Path, "home", lambda: home),
        patch.object(app, "pick_apart", lambda: app.pick()),  # the patches below don't reach another process
        patch.object(app.organize, "main", lambda a: ran.append("sort")),
        patch.object(app.cull, "main", lambda a: ran.append("scan")),
        patch.object(app.review, "main", lambda a: ran.append("review")),
        socket.socket() as busy,
    ):
        assert app.start_folder() == home
        assert "not a folder" in exits(home / "nope", "--port", 1)
        assert "own folders in" in exits(home, "--port", 1) and "own folders in" in exits(docs, "--port", 1)
        assert "own folders." in exits(q, "--port", 1)
        library = photos / "Photos Library.photoslibrary" / "originals"
        library.mkdir(parents=True)
        assert "Apple Photos" in exits(library, "--port", 1) and "Apple Photos" in exits(library.parent, "--port", 1)
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert "already open" in exits(photos, "--port", busy.getsockname()[1]) and not ran
        answers = iter([str(docs), str(photos)])  # a folder that can't be used, then a good one
        with (
            patch("tkinter.filedialog.askdirectory", lambda **k: next(answers)),
            patch("tkinter.messagebox.showerror") as complaint,
        ):
            assert app.pick() == photos and complaint.call_count == 1
        with patch("tkinter.filedialog.askdirectory", lambda **k: ""):
            assert exits("--port", 1) == "No folder chosen." and not ran
        with patch("tkinter.Tk", side_effect=tkinter.TclError("no display")):
            assert "Add the folder to the command" in exits("--port", 1) and not ran
        app.main([str(photos), "--port", "1"])
        assert ran == ["scan", "review"] and app.start_folder() == photos
        # what 0.6.0 left behind has to be read before anything is moved or scanned
        with patch.object(app.review, "adopt_log", lambda *a: ran.append("adopt")):
            app.main([str(photos), "--port", "1", "--sort-by-year"])
        assert ran[2:] == ["adopt", "sort", "scan", "review"]


def test_launcher_line_endings():
    cmd = (Path(__file__).parent.parent / "photo-cull.cmd").read_bytes()  # cmd can lose its place in files without CRLF
    assert cmd.count(b"\r\n") == cmd.count(b"\n") > 0
