"""What photo-cull remembers between runs, in an SQLite file in the report folder.

The table `choices` has what the user chose in earlier reviews, so that later ones don't ask again. Files are
recognised by their contents, so a choice still counts after they are moved or renamed.
"""

import sqlite3
from collections.abc import Generator, Iterable
from contextlib import closing, contextmanager
from pathlib import Path

VERSION = 1  # of the schema, kept in the file. When changing it, upgrade older files in Database.prepare
SCHEMA = """
CREATE TABLE IF NOT EXISTS choices (
    batch TEXT NOT NULL,        -- the page it was made on: an id in the quarantine's log.json
    kind TEXT NOT NULL,         -- exact, similar or poor
    item TEXT NOT NULL,         -- the group it was made in
    path TEXT NOT NULL,         -- where the file was at the time
    fingerprint TEXT NOT NULL,  -- see cull.fingerprint
    kept INTEGER NOT NULL,      -- 1 if it was kept or put back, 0 if removed
    PRIMARY KEY (batch, item, path)
);
CREATE INDEX IF NOT EXISTS choices_kept ON choices (batch, item, fingerprint, kind) WHERE kept;  -- for kept()
"""


class Database:
    def __init__(self, folder: Path) -> None:
        self.file = folder / "photo-cull.db"

    def prepare(self, db: sqlite3.Connection) -> None:
        (version,) = db.execute("PRAGMA user_version").fetchone()
        if version > VERSION:
            raise SystemExit(f"{self.file} was made by a newer photo-cull. Update photo-cull, then try again.")
        if version < VERSION:
            db.executescript(f"{SCHEMA} PRAGMA user_version = {VERSION};")

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection]:
        """A connection for one change, which happens completely or not at all."""
        # opened each time, because the review answers every request in a thread of its own
        with closing(sqlite3.connect(self.file)) as db, db:
            self.prepare(db)
            yield db

    def add_choices(self, rows: Iterable[tuple[str, str, str, str, str, bool]]) -> None:
        """`rows` are (batch, kind, item, path, fingerprint, kept)."""
        with self.connect() as db:
            db.executemany("INSERT OR REPLACE INTO choices VALUES (?, ?, ?, ?, ?, ?)", rows)

    def put_back(self, files: Iterable[tuple[str, str]]) -> None:
        """`files` are (batch, path), from when they were removed. Putting a file back is choosing to keep it."""
        with self.connect() as db:
            db.executemany("UPDATE choices SET kept = 1 WHERE batch = ? AND path = ?", files)

    def forget_choices(self, batch: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM choices WHERE batch = ?", (batch,))

    def kept(self) -> dict[str, dict[str, int]]:
        """-> {kind: {fingerprint: how many copies were kept together}}"""
        out: dict[str, dict[str, int]] = {}
        with self.connect() as db:
            for kind, fingerprint, copies in db.execute(
                "SELECT kind, fingerprint, MAX(copies) FROM"
                " (SELECT kind, fingerprint, COUNT(*) AS copies FROM choices"
                " WHERE kept GROUP BY batch, item, fingerprint)"
                " GROUP BY kind, fingerprint"
            ):
                out.setdefault(kind, {})[fingerprint] = copies
        return out
