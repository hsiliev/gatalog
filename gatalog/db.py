"""Gatalog catalog file: one SQLite database holding discs, their folder tree and thumbnails.

Layout (see AGENTS.md): shared `disc` and `entry` tables, plus one `thumb_<discid>` table per disc so that
removing or rescanning a disc is a cheap DROP TABLE. A catalog is a single file (`*.gatalog`).
"""
from __future__ import annotations

import os
import sqlite3
import struct
import uuid
from dataclasses import dataclass
from typing import Iterable, Iterator

from gi.repository import GLib

PAGE_SIZE = 1024             # thumbnails are ~5 KB blobs: small pages waste the least space in their overflow chains
APP_ID = 0x47414C47          # "GALG"
SCHEMA_VERSION = 1          # file format version, in PRAGMA user_version; bump on any layout change
#   1: first format (thumbnails carry a mime type: imported ones JPEG, scanned ones WebP)

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE disc (
  id INTEGER PRIMARY KEY,
  grp TEXT,                       -- group name (WhereIsIt disc group) or NULL
  name TEXT NOT NULL,
  label TEXT, fs TEXT,
  media TEXT,                     -- free text: CD / DVD / BD ...
  scanned_at INTEGER,
  sector_size INTEGER, used_bytes INTEGER,
  file_count INTEGER NOT NULL DEFAULT 0,
  folder_count INTEGER NOT NULL DEFAULT 0,
  cd_id TEXT, serial INTEGER, location TEXT, comment TEXT,
  source TEXT,                    -- 'ctf' (imported) or 'scan'
  source_path TEXT,
  thumb_schema INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE entry (
  id INTEGER PRIMARY KEY,
  disc_id INTEGER NOT NULL REFERENCES disc(id) ON DELETE CASCADE,
  parent_id INTEGER,              -- NULL = directly in the disc root
  name TEXT NOT NULL,
  is_dir INTEGER NOT NULL,
  size INTEGER, mtime INTEGER, attr INTEGER, ext TEXT,
  info TEXT,                      -- text note: image info, readme, description
  has_thumb INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX entry_browse ON entry(disc_id, parent_id, name);
CREATE INDEX entry_ext ON entry(ext);
"""

FTS = "CREATE VIRTUAL TABLE entry_fts USING fts5(name, content='entry', content_rowid='id', tokenize='trigram')"


@dataclass
class Disc:
    id: int
    grp: str | None
    name: str
    label: str
    fs: str
    media: str
    scanned_at: int | None
    sector_size: int | None
    used_bytes: int | None
    file_count: int
    folder_count: int
    cd_id: str
    serial: int | None
    location: str
    comment: str
    source: str
    source_path: str

    COLS = ("id, grp, name, label, fs, media, scanned_at, sector_size, used_bytes, file_count, folder_count, "
            "cd_id, serial, location, comment, source, source_path")


@dataclass
class Entry:
    id: int
    disc_id: int
    parent_id: int | None
    name: str
    is_dir: bool
    size: int
    mtime: int | None
    attr: int | None
    ext: str
    info: str
    has_thumb: bool

    COLS = "id, disc_id, parent_id, name, is_dir, size, mtime, attr, ext, info, has_thumb"


def _entry(row) -> Entry:
    return Entry(row[0], row[1], row[2], row[3], bool(row[4]), row[5] or 0, row[6], row[7], row[8] or '',
                 row[9] or '', bool(row[10]))


def _disc(row) -> Disc:
    r = [("" if v is None and i in (3, 4, 5, 11, 13, 14, 15, 16) else v) for i, v in enumerate(row)]
    return Disc(*r)


def sort_key(name: str) -> str:
    """The order names are listed in: ignores case, and "Disc 2" comes before "Disc 10"."""
    return GLib.utf8_collate_key_for_filename(name.casefold(), -1)


def _listing_key(e: Entry) -> tuple[bool, str]:
    return not e.is_dir, sort_key(e.name)          # folders first


def thumb_table(disc_id: int) -> str:
    return f'thumb_{int(disc_id)}'


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            return None
        m = data[i + 1]
        if m in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack_from('>HH', data, i + 5)
            return w, h
        i += 2 + struct.unpack_from('>H', data, i + 2)[0]
    return None


def unsaved_dir() -> str:
    """Where catalogs live until the user saves them (new and imported ones)."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    path = os.path.join(base, "gatalog", "unsaved")
    os.makedirs(path, exist_ok=True)
    return path


def new_unsaved_path(stem: str) -> str:
    safe = "".join(c if c.isalnum() or c in " -_." else "_" for c in stem).strip() or "catalog"
    while True:
        path = os.path.join(unsaved_dir(), f"{safe}-{uuid.uuid4().hex[:8]}.gatalog")
        if not os.path.exists(path):
            return path


def delete_catalog_files(path: str) -> None:
    for suffix in ("", "-wal", "-shm", ".partial"):
        try:
            os.remove(path + suffix)
        except FileNotFoundError:
            pass


def write_copy(src_path: str, dest: str) -> None:
    """Write a consistent copy of a catalog (safe while it is open elsewhere). An existing `dest` is replaced."""
    tmp = dest + ".partial"
    if os.path.exists(tmp):
        os.remove(tmp)
    src = sqlite3.connect(src_path)
    try:
        src.execute(f'PRAGMA page_size = {PAGE_SIZE}')      # saving also rewrites older catalogs with this page size
        src.execute("VACUUM INTO ?", (tmp,))
    finally:
        src.close()
    os.replace(tmp, dest)
    for suffix in ("-wal", "-shm"):             # leftovers of a replaced catalog must not mix with the new file
        try:
            os.remove(dest + suffix)
        except FileNotFoundError:
            pass


class CatalogDB:
    def __init__(self, path: str, conn: sqlite3.Connection):
        self.path, self.conn = path, conn

    # ------------------------------------------------------------------ open / create
    @classmethod
    def create(cls, path: str, name: str = '') -> 'CatalogDB':
        if os.path.exists(path):
            raise FileExistsError(path)
        conn = sqlite3.connect(path)
        conn.execute(f'PRAGMA page_size = {PAGE_SIZE}')       # must precede the first table, like auto_vacuum
        conn.execute('PRAGMA auto_vacuum = INCREMENTAL')      # must precede the first table
        conn.executescript(SCHEMA)
        conn.execute(FTS)
        conn.execute(f'PRAGMA application_id = {APP_ID}')
        conn.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
        conn.execute("INSERT INTO meta VALUES ('name', ?)", (name or os.path.splitext(os.path.basename(path))[0],))
        conn.commit()
        return cls._tune(cls(path, conn))

    @classmethod
    def open(cls, path: str) -> 'CatalogDB':
        conn = sqlite3.connect(path)
        try:
            app_id = conn.execute('PRAGMA application_id').fetchone()[0]
        except sqlite3.DatabaseError as e:
            conn.close()
            raise ValueError(f'{path} is not a Gatalog catalog') from e
        if app_id != APP_ID:
            conn.close()
            raise ValueError(f'{path} is not a Gatalog catalog')
        version = conn.execute('PRAGMA user_version').fetchone()[0]
        if version != SCHEMA_VERSION:
            conn.close()
            raise ValueError(f'{path} uses catalog format {version}, this Gatalog reads format {SCHEMA_VERSION}'
                             + (' (it was made by a newer Gatalog)' if version > SCHEMA_VERSION else ''))
        return cls._tune(cls(path, conn))

    @staticmethod
    def _tune(db: 'CatalogDB') -> 'CatalogDB':
        db.conn.execute('PRAGMA foreign_keys = ON')
        db.conn.execute('PRAGMA journal_mode = DELETE')     # one file; a journal exists only during a write (also converts older WAL catalogs)
        db.conn.execute('PRAGMA synchronous = NORMAL')
        return db

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str, default: str = '') -> str:
        row = self.conn.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str):
        self.conn.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (key, value))
        self.conn.commit()

    @property
    def name(self) -> str:
        return self.get_meta('name') or os.path.splitext(os.path.basename(self.path))[0]

    # ------------------------------------------------------------------ writing
    def begin_disc(self, **f) -> int:
        """Insert a disc row (no commit) and create its thumbnail table. Returns the disc id."""
        cur = self.conn.execute(
            'INSERT INTO disc (grp, name, label, fs, media, scanned_at, sector_size, used_bytes, cd_id, serial, '
            'location, comment, source, source_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (f.get('grp'), f['name'], f.get('label'), f.get('fs'), f.get('media'), f.get('scanned_at'),
             f.get('sector_size'), f.get('used_bytes'), f.get('cd_id'), f.get('serial'), f.get('location'),
             f.get('comment'), f.get('source'), f.get('source_path')))
        disc_id = cur.lastrowid
        self.conn.execute(f'CREATE TABLE {thumb_table(disc_id)} (entry_id INTEGER PRIMARY KEY, mime TEXT, '
                          'w INTEGER, h INTEGER, data BLOB NOT NULL) WITHOUT ROWID')
        return disc_id

    def next_entry_id(self) -> int:
        return (self.conn.execute('SELECT COALESCE(MAX(id), 0) FROM entry').fetchone()[0]) + 1

    def add_entries(self, rows: Iterable[tuple]):
        """rows: (id, disc_id, parent_id, name, is_dir, size, mtime, attr, ext, info, has_thumb)"""
        self.conn.executemany('INSERT INTO entry VALUES (?,?,?,?,?,?,?,?,?,?,?)', rows)

    def add_thumbs(self, disc_id: int, rows: Iterable[tuple]):
        """rows: (entry_id, data) for JPEGs taken as they are (imported ones), or (entry_id, data, mime, w, h)."""
        out = []
        for row in rows:
            if len(row) == 2:
                w, h = jpeg_size(row[1]) or (None, None)
                out.append((row[0], 'image/jpeg', w, h, row[1]))
            else:
                out.append((row[0], row[2], row[3], row[4], row[1]))
        self.conn.executemany(f'INSERT INTO {thumb_table(disc_id)} VALUES (?,?,?,?,?)', out)

    def finish_disc(self, disc_id: int, new_ids: Iterable[int] | None = None):
        """Update counts, index the names for search and commit the disc. `new_ids`: the entries just added to a
        disc that was already indexed."""
        self.conn.execute(
            'UPDATE disc SET file_count=(SELECT COUNT(*) FROM entry WHERE disc_id=? AND is_dir=0), '
            'folder_count=(SELECT COUNT(*) FROM entry WHERE disc_id=? AND is_dir=1) WHERE id=?',
            (disc_id, disc_id, disc_id))
        index = 'INSERT INTO entry_fts(rowid, name) SELECT id, name FROM entry WHERE '
        if new_ids is None:
            self.conn.execute(index + 'disc_id=?', (disc_id,))
        else:
            self.conn.executemany(index + 'id=?', ((i,) for i in new_ids))
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def remove_disc(self, disc_id: int):
        self.delete_disc(disc_id)
        self.conn.commit()
        self.conn.execute('PRAGMA incremental_vacuum')

    def delete_disc(self, disc_id: int):
        """Take a disc out, as part of the transaction in progress."""
        c = self.conn
        c.execute("INSERT INTO entry_fts(entry_fts, rowid, name) SELECT 'delete', id, name FROM entry WHERE disc_id=?",
                  (disc_id,))
        c.execute('DELETE FROM disc WHERE id=?', (disc_id,))       # cascades to entry
        c.execute(f'DROP TABLE IF EXISTS {thumb_table(disc_id)}')

    # ------------------------------------------------------------------ reading
    def discs(self) -> list[Disc]:
        rows = self.conn.execute(f'SELECT {Disc.COLS} FROM disc')
        return sorted((_disc(r) for r in rows),         # ungrouped first, then group by group
                      key=lambda d: (bool(d.grp), sort_key(d.grp or ''), sort_key(d.name)))

    def disc(self, disc_id: int) -> Disc | None:
        row = self.conn.execute(f'SELECT {Disc.COLS} FROM disc WHERE id=?', (disc_id,)).fetchone()
        return _disc(row) if row else None

    def children(self, disc_id: int, parent_id: int | None) -> list[Entry]:
        if parent_id is None:
            q, args = 'disc_id=? AND parent_id IS NULL', (disc_id,)
        else:
            q, args = 'disc_id=? AND parent_id=?', (disc_id, parent_id)
        rows = self.conn.execute(f'SELECT {Entry.COLS} FROM entry WHERE {q}', args)
        return sorted((_entry(r) for r in rows), key=_listing_key)

    def subfolders(self, disc_id: int, parent_id: int | None) -> list[Entry]:
        return [e for e in self.children(disc_id, parent_id) if e.is_dir]

    def tree_children(self, disc_id: int, parent_id: int | None) -> list[tuple[Entry, bool]]:
        """Subfolders of a folder with a flag telling whether each has subfolders itself (for the sidebar tree)."""
        if parent_id is None:
            q, args = 'e.disc_id=? AND e.parent_id IS NULL', (disc_id,)
        else:
            q, args = 'e.disc_id=? AND e.parent_id=?', (disc_id, parent_id)
        cols = ', '.join('e.' + c.strip() for c in Entry.COLS.split(','))
        rows = self.conn.execute(
            f'SELECT {cols}, EXISTS(SELECT 1 FROM entry c WHERE c.parent_id=e.id AND c.is_dir=1) FROM entry e '
            f'WHERE {q} AND e.is_dir=1', args)
        return sorted(((_entry(r[:11]), bool(r[11])) for r in rows), key=lambda t: _listing_key(t[0]))

    def entry(self, entry_id: int) -> Entry | None:
        row = self.conn.execute(f'SELECT {Entry.COLS} FROM entry WHERE id=?', (entry_id,)).fetchone()
        return _entry(row) if row else None

    def path_of(self, entry_id: int) -> list[Entry]:
        """Entries from the top folder down to `entry_id`."""
        out = []
        cur: int | None = entry_id
        while cur is not None:
            e = self.entry(cur)
            if e is None:
                break
            out.append(e)
            cur = e.parent_id
        return out[::-1]

    def thumbnail(self, disc_id: int, entry_id: int) -> bytes | None:
        try:
            row = self.conn.execute(f'SELECT data FROM {thumb_table(disc_id)} WHERE entry_id=?', (entry_id,)).fetchone()
        except sqlite3.OperationalError:
            return None
        return row[0] if row else None

    def folder_summary(self, disc_id: int, parent_id: int | None) -> tuple[int, int, int]:
        """(folders, files, bytes of files) directly inside."""
        if parent_id is None:
            q, args = 'disc_id=? AND parent_id IS NULL', (disc_id,)
        else:
            q, args = 'disc_id=? AND parent_id=?', (disc_id, parent_id)
        d, f, s = self.conn.execute(
            f'SELECT COALESCE(SUM(is_dir),0), COALESCE(SUM(1-is_dir),0), COALESCE(SUM(CASE WHEN is_dir=0 THEN size END),0) '
            f'FROM entry WHERE {q}', args).fetchone()
        return d, f, s

    def search(self, text: str, limit: int = 500) -> list[tuple[Entry, str]]:
        """Entries whose name contains `text` (case-insensitive). Returns (entry, disc name)."""
        text = text.strip()
        if not text:
            return []
        if len(text) >= 3:
            quoted = '"' + text.replace('"', '""') + '"'
            rows = self.conn.execute(
                f'SELECT {", ".join("e." + c.strip() for c in Entry.COLS.split(","))}, d.name FROM entry_fts f '
                'JOIN entry e ON e.id=f.rowid JOIN disc d ON d.id=e.disc_id WHERE entry_fts MATCH ? '
                'ORDER BY e.is_dir DESC, e.name COLLATE NOCASE LIMIT ?', (quoted, limit)).fetchall()
        else:
            like = '%' + text.replace('%', r'\%').replace('_', r'\_') + '%'
            rows = self.conn.execute(
                f'SELECT {", ".join("e." + c.strip() for c in Entry.COLS.split(","))}, d.name FROM entry e '
                "JOIN disc d ON d.id=e.disc_id WHERE e.name LIKE ? ESCAPE '\\' "
                'ORDER BY e.is_dir DESC, e.name COLLATE NOCASE LIMIT ?', (like, limit)).fetchall()
        # SQL picks which matches make the limit; they are then listed like everything else
        return sorted(((_entry(r[:11]), r[11]) for r in rows), key=lambda t: _listing_key(t[0]))

    def totals(self) -> tuple[int, int, int]:
        """(discs, files, bytes) of the whole catalog."""
        n = self.conn.execute('SELECT COUNT(*) FROM disc').fetchone()[0]
        f = self.conn.execute('SELECT COALESCE(SUM(file_count),0) FROM disc').fetchone()[0]
        s = self.conn.execute('SELECT COALESCE(SUM(used_bytes),0) FROM disc').fetchone()[0]
        return n, f, s
