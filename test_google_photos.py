import base64
import hashlib
import json
import tempfile
from pathlib import Path

from google_photos import to_trash


def test():
    with tempfile.TemporaryDirectory() as t:
        lib, q = Path(t) / "lib", Path(t) / "q"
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

        def sha(b):
            return base64.b64encode(hashlib.sha1(b).digest()).decode()

        assert to_trash(q, lib) == (sorted([sha(b"blur"), sha(b"video")]), 1)
        (Path(t) / "empty").mkdir()
        try:
            to_trash(q, Path(t) / "empty")
            raise AssertionError("ran without a library to protect")
        except SystemExit:
            pass
    js = (Path(__file__).parent / "google_photos.js").read_text("utf-8")
    assert js.count("/*HASHES*/") == 1 and js.isascii()
