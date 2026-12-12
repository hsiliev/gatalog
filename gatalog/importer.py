"""Fill a Gatalog catalog from a WhereIsIt .ctf file, or from a folder / mounted disc (a scan)."""
from __future__ import annotations

import calendar
import os
import threading
import time
from typing import Callable

from .ctf import CtfCatalog, Disc, DiscGroup
from .db import CatalogDB

Progress = Callable[[str, float], None]     # message, fraction 0..1 (or -1 when unknown)


class Cancelled(Exception):
    pass


def _check(cancel: threading.Event | None):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def naive_local(ts: float) -> int:
    """Unix time as local wall-clock seconds. Catalog times are stored this way (WhereIsIt stores local time
    with no zone), and are shown without any zone conversion."""
    return calendar.timegm(time.localtime(ts)[:6])


def _ext(name: str) -> str:
    base, dot, ext = name.rpartition('.')
    return ext.lower() if dot and base else ''


def import_ctf(ctf_path: str, db_path: str, codepage: str = 'cp1251', progress: Progress | None = None,
               cancel: threading.Event | None = None) -> str:
    """Convert a .ctf catalog into a new Gatalog file at `db_path`. Written to a temporary file first, so a
    failed or cancelled import leaves nothing behind. Returns `db_path`."""
    if os.path.exists(db_path):
        raise FileExistsError(db_path)
    tmp = db_path + '.partial'
    for suffix in ('', '-wal', '-shm'):
        if os.path.exists(tmp + suffix):
            os.remove(tmp + suffix)
    db = None
    try:
        with CtfCatalog(ctf_path, codepage) as cat:
            # the name is the file's, as the user knows it; the name stored inside the .ctf can be shorter
            db = CatalogDB.create(tmp, os.path.splitext(os.path.basename(ctf_path))[0] or cat.name)
            db.set_meta('ctf_name', cat.name)
            db.set_meta('source', 'ctf')
            db.set_meta('source_file', os.path.basename(ctf_path))
            db.set_meta('imported_at', str(int(time.time())))
            if cat.user:
                db.set_meta('user', cat.user)
            done = 0
            for rec in cat.records():
                _check(cancel)
                if isinstance(rec, DiscGroup):
                    continue
                if progress:
                    progress(f'Importing {rec.name}', done / max(cat.record_count, 1))
                _import_disc(db, rec, cancel)
                done += 1
        db.conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        db.close()
        db = None
        for suffix in ('-wal', '-shm'):
            if os.path.exists(tmp + suffix):
                os.remove(tmp + suffix)
        os.rename(tmp, db_path)
    except BaseException:
        if db is not None:
            db.close()
        for suffix in ('', '-wal', '-shm'):
            if os.path.exists(tmp + suffix):
                os.remove(tmp + suffix)
        raise
    return db_path


def _import_disc(db: CatalogDB, d: Disc, cancel):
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

    for f in d.root_files():
        add(None, f.name, False, f.size, f.mtime, f.attr, f.info, f.thumb)
    stack: list[int] = []                      # stack[level - 1] = entry id of the open folder at that level
    for fo in d.folders():
        _check(cancel)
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
IMAGE_EXTS = {'jpg', 'jpeg', 'png', 'gif', 'bmp', 'tif', 'tiff', 'webp'}


def make_thumbnail(path: str, size: int = 160, quality: int = 70) -> tuple[bytes, int, int] | None:
    """WebP thumbnail of an image file via GdkPixbuf (decodes at reduced size where the format allows)."""
    try:
        import gi
        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf, GLib
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
        if pb.get_has_alpha():
            pb = pb.composite_color_simple(pb.get_width(), pb.get_height(), GdkPixbuf.InterpType.BILINEAR,
                                           255, 8, 0xFFFFFF, 0xFFFFFF)
        ok, data = pb.save_to_bufferv('webp', ['quality'], [str(quality)])
        return (bytes(data), pb.get_width(), pb.get_height()) if ok else None
    except Exception:       # noqa: BLE001 - unreadable or unsupported image: no thumbnail
        return None


def scan_folder(db: CatalogDB, root: str, name: str, label: str = '', fs: str = '', thumbnails: bool = True,
                thumb_size: int = 160, progress: Progress | None = None,
                cancel: threading.Event | None = None) -> int:
    """Add the contents of `root` to `db` as a new disc. Returns the disc id."""
    disc_id = db.begin_disc(name=name, label=label or name, fs=fs, scanned_at=naive_local(time.time()), sector_size=2048,
                            source='scan', source_path=root)
    try:
        next_id = db.next_entry_id()
        rows: list[tuple] = []
        thumbs: list[tuple[int, bytes]] = []
        total = [0, 0]

        def walk(path: str, parent: int | None) -> int:
            nonlocal next_id
            size_sum = 0
            try:
                items = sorted(os.scandir(path), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            except OSError:
                return 0
            for it in items:
                _check(cancel)
                try:
                    st = it.stat(follow_symlinks=False)
                except OSError:
                    continue
                eid = next_id
                next_id += 1
                if it.is_dir(follow_symlinks=False):
                    idx = len(rows)
                    rows.append(None)
                    sub = walk(it.path, eid)
                    rows[idx] = (eid, disc_id, parent, it.name, 1, sub, naive_local(st.st_mtime), st.st_mode, '', None, 0)
                    size_sum += sub
                else:
                    ext = _ext(it.name)
                    info, has = None, 0
                    if thumbnails and ext in IMAGE_EXTS:
                        t = make_thumbnail(it.path, thumb_size)
                        if t:
                            thumbs.append((eid, t[0], 'image/webp', t[1], t[2]))
                            info, has = f'{t[1]} x {t[2]} (thumbnail)', 1
                    rows.append((eid, disc_id, parent, it.name, 0, st.st_size, naive_local(st.st_mtime), st.st_mode, ext,
                                 None, has))
                    size_sum += st.st_size
                    total[0] += 1
                    if progress and total[0] % 50 == 0:
                        progress(f'Scanning {it.name}', -1)
            return size_sum

        used = walk(root, None)
        db.add_entries(rows)
        db.add_thumbs(disc_id, thumbs)
        db.conn.execute('UPDATE disc SET used_bytes=? WHERE id=?', (used, disc_id))
        db.finish_disc(disc_id)
    except BaseException:
        db.rollback()
        db.conn.execute(f'DROP TABLE IF EXISTS thumb_{int(disc_id)}')
        db.conn.commit()
        raise
    return disc_id
