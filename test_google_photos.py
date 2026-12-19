import base64
import hashlib
import json
from pathlib import Path

import pytest

from google_photos import to_trash


def test(tmp_path):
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

    def sha(b):
        return base64.b64encode(hashlib.sha1(b).digest()).decode()

    assert to_trash(q, lib) == (sorted([sha(b"blur"), sha(b"video")]), 1)
    (tmp_path / "empty").mkdir()
    with pytest.raises(SystemExit, match="No photos found"):
        to_trash(q, tmp_path / "empty")
    js = (Path(__file__).parent / "google_photos.js").read_text("utf-8")
    assert js.count("/*HASHES*/") == 1 and js.isascii()
