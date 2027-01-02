"""Fill a Gatalog catalog from a WhereIsIt .ctf file, or from a folder / mounted disc (a scan)."""
from __future__ import annotations

import calendar
import os
import threading
import time
from typing import Callable

from .ctf import CtfCatalog, Disc, DiscGroup
from . import thumbs
from .db import CatalogDB

Progress = Callable[[str, float], None]     # message, fraction 0..1 (or -1 when unknown)


class Cancelled(Exception):
    pass


def _check(cancel: threading.Event | None):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


class _Meter:
    """Reports the share of a job done, each time it has grown by a thousandth."""

    def __init__(self, progress: Progress | None, total: int):
        self.progress, self.total = progress, max(total, 1)
        self.done, self.shown = 0, -1

    def step(self, message: str, weight: int):
        """Before doing `weight` of the total."""
        share = min(self.done / self.total, 1.0)
        self.done += weight
        if self.progress and int(share * 1000) != self.shown:
            self.shown = int(share * 1000)
            self.progress(message, share)


def naive_local(ts: float) -> int:
    """Unix time as local wall-clock seconds. Catalog times are stored this way (WhereIsIt stores local time
    with no zone), and are shown without any zone conversion."""
    return calendar.timegm(time.localtime(ts)[:6])


def _ext(name: str) -> str:
    base, dot, ext = name.rpartition('.')
    return ext.lower() if dot and base else ''


def _remove_database(path: str):
    """The database file and the journal files SQLite keeps next to it, whichever exist."""
    for suffix in ('', '-wal', '-shm'):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)


def _set_catalog_details(db: CatalogDB, cat: CtfCatalog, ctf_path: str):
    db.set_meta('ctf_name', cat.name)
    db.set_meta('source', 'ctf')
    db.set_meta('source_file', os.path.basename(ctf_path))
    db.set_meta('imported_at', str(int(time.time())))
    if cat.user:
        db.set_meta('user', cat.user)


def _entries(cat: CtfCatalog) -> int:
    """Files and folders in all discs, as their headers say (nothing is unpacked to count them)."""
    return sum(r.file_count + r.folder_count for r in cat.records() if isinstance(r, Disc))


def count_entries(ctf_path: str, codepage: str = 'cp1251') -> int:
    with CtfCatalog(ctf_path, codepage) as cat:
        return _entries(cat)


def _import_discs(db: CatalogDB, cat: CtfCatalog, progress: Progress | None, cancel: threading.Event | None):
    meter = _Meter(progress, _entries(cat))
    for rec in cat.records():
        _check(cancel)
        if isinstance(rec, DiscGroup):
            continue
        _import_disc(db, rec, meter, cancel)


def _fill_from_ctf(ctf_path: str, db_path: str, codepage: str, progress: Progress | None,
                   cancel: threading.Event | None):
    with CtfCatalog(ctf_path, codepage) as cat:
        # the name is the file's, as the user knows it; the name stored inside the .ctf can be shorter
        db = CatalogDB.create(db_path, os.path.splitext(os.path.basename(ctf_path))[0] or cat.name)
        try:
            _set_catalog_details(db, cat, ctf_path)
            _import_discs(db, cat, progress, cancel)
            db.conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        finally:
            db.close()


def import_ctf(ctf_path: str, db_path: str, codepage: str = 'cp1251', progress: Progress | None = None,
               cancel: threading.Event | None = None) -> str:
    """Convert a .ctf catalog into a new Gatalog file at `db_path`. Written to a temporary file first, so a
    failed or cancelled import leaves nothing behind. Returns `db_path`."""
    if os.path.exists(db_path):
        raise FileExistsError(db_path)
    tmp = db_path + '.partial'
    _remove_database(tmp)
    try:
        _fill_from_ctf(ctf_path, tmp, codepage, progress, cancel)
        os.rename(tmp, db_path)
    finally:
        _remove_database(tmp)          # after a success, only journal files can be left
    return db_path


def _import_disc(db: CatalogDB, d: Disc, meter: _Meter, cancel):
    disc_id = db.begin_disc(
        grp=d.group, name=d.name, label=d.label, fs=d.fs, scanned_at=d.scanned_at, sector_size=d.sector_size,
        used_bytes=d.used_bytes, cd_id=d.cd_id, serial=d.serial, comment=d.comment, source='ctf')
    next_id = db.next_entry_id()
    rows: list[tuple] = []
    thumbs: list[tuple[int, bytes]] = []

    def add(parent, name, is_dir, size, mtime, attr, info, thumb) -> int:
        nonlocal next_id
        eid = next_id
        next_id += 1
        rows.append((eid, disc_id, parent, name, int(is_dir), size, mtime, attr, '' if is_dir else _ext(name),
                     info or None, int(bool(thumb))))
        if thumb:
            thumbs.append((eid, thumb))
        return eid

    message = f'Importing {d.name}'
    root_files = d.root_files()
    meter.step(message, len(root_files))
    for f in root_files:
        add(None, f.name, False, f.size, f.mtime, f.attr, f.info, f.thumb)
    stack: list[int] = []                      # stack[level - 1] = entry id of the open folder at that level
    for fo in d.folders():
        _check(cancel)
        meter.step(message, 1 + len(fo.files))
        del stack[fo.level - 1:]
        parent = stack[-1] if stack else None
        fid = add(parent, fo.name, True, fo.size, fo.mtime, fo.attr, fo.info, fo.thumb)
        stack.append(fid)
        for f in fo.files:
            add(fid, f.name, False, f.size, f.mtime, f.attr, f.info, f.thumb)
    db.add_entries(rows)
    db.add_thumbs(disc_id, thumbs)
    db.finish_disc(disc_id)


# ----------------------------------------------------------------------------- scanning a folder / disc
class _Merge:
    """Walks a folder into a disc, adding what the disc lacks: entries, and thumbnails of images that have none.
    A new disc lacks everything.

    The folder is listed first. The pictures are read afterwards, all together, in the order they are on the disc."""

    def __init__(self, db: CatalogDB, disc_id: int, image_exts: set[str], thumb_size: int, progress: Progress | None,
                 cancel: threading.Event | None, strict: bool = False):
        self.db, self.disc_id, self.image_exts, self.thumb_size = db, disc_id, image_exts, thumb_size
        self.progress, self.cancel, self.strict = progress, cancel, strict
        self.next_id = db.next_entry_id()
        self.rows: list[tuple] = []             # new entries
        self.thumbs: list[tuple] = []
        self.pictures: list[tuple] = []         # (file number, path, entry id) of those to make a thumbnail of
        self.seen = 0                           # files listed
        self.grown: list[tuple[int, int]] = []  # (bytes added, old folder)
        self.known: dict = {}                   # parent id -> [(id, name, is_dir, has_thumb)]
        for eid, parent, name, is_dir, has_thumb in db.conn.execute(
                'SELECT id, parent_id, name, is_dir, has_thumb FROM entry WHERE disc_id=?', (disc_id,)):
            self.known.setdefault(parent, []).append((eid, name, bool(is_dir), bool(has_thumb)))

    def _unreadable(self, error: OSError):
        if self.strict:     # the old entry is about to be replaced: a partial reading must not take its place
            raise error

    def _match(self, items: list, parent: int | None) -> dict:
        """path -> (id, has_thumb) of the items the disc already lists. Names are compared exactly first, then
        ignoring case (old file systems are read with other capitals than WhereIsIt saw)."""
        left = {(name, is_dir): (eid, thumb) for eid, name, is_dir, thumb in self.known.get(parent, ())}
        found = {}
        for path, name, is_dir in items:
            if (name, is_dir) in left:
                found[path] = left.pop((name, is_dir))
        folded = {(name.casefold(), is_dir): value for (name, is_dir), value in left.items()}
        for path, name, is_dir in items:
            if path not in found and (name.casefold(), is_dir) in folded:
                found[path] = folded.pop((name.casefold(), is_dir))
        return found

    def _listing(self, path: str) -> list[os.DirEntry]:
        """Folders first, then files, by name."""
        try:
            return sorted(os.scandir(path), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        except OSError as e:
            self._unreadable(e)
            return []

    def _stat(self, item: os.DirEntry) -> os.stat_result | None:
        try:
            return item.stat(follow_symlinks=False)
        except OSError as e:
            self._unreadable(e)
            return None

    def _new_id(self) -> int:
        self.next_id += 1
        return self.next_id - 1

    def walk(self, path: str, parent: int | None) -> int:
        """Returns the bytes added under `path`."""
        added = 0
        items = self._listing(path)
        found = self._match([(i.path, i.name, i.is_dir(follow_symlinks=False)) for i in items], parent)
        for it in items:
            _check(self.cancel)
            if (st := self._stat(it)) is None:
                continue
            add = self._folder if it.is_dir(follow_symlinks=False) else self._file
            added += add(it, st, parent, found.get(it.path))
        return added

    def _folder(self, it: os.DirEntry, st: os.stat_result, parent: int | None, old: tuple | None) -> int:
        if old is not None:
            if added := self.walk(it.path, old[0]):
                self.grown.append((added, old[0]))
            return added
        eid, place = self._new_id(), len(self.rows)
        self.rows.append(None)                  # placed before its contents, filled in once they are counted
        size = self.walk(it.path, eid)
        self.rows[place] = (eid, self.disc_id, parent, it.name, 1, size, naive_local(st.st_mtime), st.st_mode, '',
                            None, 0)
        return size

    def _file(self, it: os.DirEntry, st: os.stat_result, parent: int | None, old: tuple | None) -> int:
        self._count()
        ext = _ext(it.name)
        eid = self._new_id() if old is None else old[0]
        if ext in self.image_exts and (old is None or not old[1]):
            self.pictures.append((it.inode(), it.path, eid))
        if old is not None:
            return 0
        self.rows.append((eid, self.disc_id, parent, it.name, 0, st.st_size, naive_local(st.st_mtime), st.st_mode, ext,
                          None, 0))
        return st.st_size

    def _count(self):
        self.seen += 1
        if self.progress and self.seen % 100 == 0:
            self.progress(f'Counting files, {self.seen:,} so far', -1)

    def _make_thumbnails(self):
        """The file number stands for the place on the disc: Linux gives no better one without root, and on
        optical discs and ext4 it follows the order in which the files were written."""
        meter = _Meter(self.progress, len(self.pictures))
        jobs = (((eid, path), path) for _number, path, eid in sorted(self.pictures))
        for (eid, path), made in thumbs.thumbnails(jobs, self.thumb_size, lambda: _check(self.cancel)):
            meter.step(f'Scanning {os.path.basename(path)}', 1)
            if made:
                self.thumbs.append((eid, made[0], 'image/webp', made[1], made[2]))

    def run(self, root: str) -> int:
        """Walk `root` and write what was found (no commit). Returns the bytes added."""
        added = self.walk(root, None)
        self._make_thumbnails()
        self.db.add_entries(self.rows)
        self.db.add_thumbs(self.disc_id, self.thumbs)
        self.db.conn.executemany('UPDATE entry SET has_thumb=1 WHERE id=?', ((row[0],) for row in self.thumbs))
        self.db.conn.executemany('UPDATE entry SET size=COALESCE(size, 0)+? WHERE id=?', self.grown)
        return added


def scan_folder(db: CatalogDB, root: str, name: str, label: str = '', fs: str = '', thumbnails: bool = True,
                thumb_size: int = 160, progress: Progress | None = None,
                cancel: threading.Event | None = None, replace: int | None = None) -> int:
    """Add the contents of `root` to `db` as a new disc. Returns the disc id. With `replace`, the new disc takes the
    place of that one (keeping its group, location and comment), which goes only if all of `root` could be read."""
    old = db.disc(replace) if replace is not None else None
    kept = {} if old is None else dict(grp=old.grp, location=old.location, comment=old.comment)
    disc_id = db.begin_disc(name=name, label=label or name, fs=fs, scanned_at=naive_local(time.time()), sector_size=2048,
                            source='scan', source_path=root, **kept)
    try:
        image_exts = thumbs.image_extensions() if thumbnails else set()
        used = _Merge(db, disc_id, image_exts, thumb_size, progress, cancel, strict=old is not None).run(root)
        db.conn.execute('UPDATE disc SET used_bytes=? WHERE id=?', (used, disc_id))
        if old is not None:
            db.delete_disc(old.id)
        db.finish_disc(disc_id)
    except BaseException:
        db.rollback()
        db.conn.execute(f'DROP TABLE IF EXISTS thumb_{int(disc_id)}')
        db.conn.commit()
        raise
    if old is not None:
        db.conn.execute('PRAGMA incremental_vacuum')
    return disc_id


def update_disc(db: CatalogDB, disc_id: int, root: str, thumbnails: bool = True, thumb_size: int = 160,
                progress: Progress | None = None, cancel: threading.Event | None = None) -> int:
    """Add to a disc the files, folders and thumbnails found in `root` that it lacks. Nothing is removed or
    overwritten. Returns the disc id."""
    try:
        image_exts = thumbs.image_extensions() if thumbnails else set()
        merge = _Merge(db, disc_id, image_exts, thumb_size, progress, cancel)
        added = merge.run(root)
        db.conn.execute('UPDATE disc SET used_bytes=COALESCE(used_bytes, 0)+?, scanned_at=? WHERE id=?',
                        (added, naive_local(time.time()), disc_id))
        db.finish_disc(disc_id, new_ids=[row[0] for row in merge.rows])
    except BaseException:
        db.rollback()
        raise
    return disc_id
