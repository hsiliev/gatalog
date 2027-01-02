"""Importing a catalog, with a stand-in for the .ctf reader: real .ctf files are the user's and not in the repo."""
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from gatalog import importer  # noqa: E402
from gatalog.ctf import Disc, DiscGroup, FileEntry, Folder  # noqa: E402
from gatalog.db import CatalogDB, jpeg_size  # noqa: E402

# the start of a JPEG, up to the frame header that holds the size: 192 wide, 128 high
JPEG = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08\x00\x80\x00\xc0\x03\x00\x00"


class FakeDisc(Disc):
    """A disc record with its contents given instead of read from a file."""

    def __init__(self, name, group=None, root=(), folders=()):
        self.name, self.group, self._root, self._folders = name, group, list(root), list(folders)
        self.label, self.fs, self.scanned_at, self.sector_size, self.used_bytes = "LABEL", "CDFS", 1000, 2048, 4096
        self.cd_id, self.serial, self.comment = "", 7, "note"
        self.file_count = len(self._root) + sum(len(f.files) for f in self._folders)
        self.folder_count = len(self._folders)

    def root_files(self):
        return self._root

    def folders(self):
        return iter(self._folders)


class FakeCatalog:
    records_given: list = []

    def __init__(self, path, codepage):
        self.name, self.user, self.record_count = "Inner name", "me", 2

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def records(self):
        return iter(self.records_given)


def two_discs():
    photo = FileEntry("a.JPG", 10, 100, 0, "640 x 480", JPEG)
    deep = Folder(2, "Rome", 10, 100, 0, "", None, [photo])
    top = Folder(1, "Photos", 10, 100, 0, "about", JPEG, [])
    other = Folder(1, "Other", 1, 100, 0, "", None, [FileEntry(".hidden", 1, 100, 0)])
    return [DiscGroup("Trips", 1), FakeDisc("One", "Trips", [FileEntry("readme.MD", 3, 100, 32)], [top, deep, other]),
            FakeDisc("Two")]


def run_import(records, out, **how):
    real = importer.CtfCatalog
    FakeCatalog.records_given = records
    importer.CtfCatalog = FakeCatalog
    try:
        return importer.import_ctf("/somewhere/My Discs.CTF", out, **how)
    finally:
        importer.CtfCatalog = real


def test_import_keeps_the_tree_thumbnails_and_disc_details():
    out = os.path.join(tempfile.mkdtemp(), "c.gatalog")
    said = []
    assert run_import(two_discs(), out, progress=lambda m, f: said.append((m, f))) == out
    # One: 1 root file, then Photos (1), Rome (1 + 1) and Other (1 + 1) of 6 entries
    assert said == [("Importing One", 0.0), ("Importing One", 1 / 6), ("Importing One", 2 / 6),
                    ("Importing One", 4 / 6), ("Importing Two", 1.0)]
    assert os.listdir(os.path.dirname(out)) == ["c.gatalog"]
    db = CatalogDB.open(out)
    assert (db.name, db.get_meta("ctf_name"), db.get_meta("source"), db.get_meta("source_file"), db.get_meta("user")) \
        == ("My Discs", "Inner name", "ctf", "My Discs.CTF", "me")
    assert int(db.get_meta("imported_at")) > 0
    two, one = db.discs()
    assert (one.name, one.grp, one.label, one.fs, one.scanned_at, one.used_bytes, one.serial, one.comment, one.source) \
        == ("One", "Trips", "LABEL", "CDFS", 1000, 4096, 7, "note", "ctf")
    assert (one.file_count, one.folder_count, two.name, two.file_count) == (3, 3, "Two", 0)
    top = db.children(one.id, None)
    assert [(e.name, e.is_dir, e.ext, e.info, e.has_thumb) for e in top] == [
        ("Other", True, "", "", False), ("Photos", True, "", "about", True), ("readme.MD", False, "md", "", False)]
    rome = db.children(one.id, top[1].id)[0]
    photo = db.children(one.id, rome.id)[0]
    assert (rome.name, photo.name, photo.ext, photo.size, photo.mtime, photo.info) \
        == ("Rome", "a.JPG", "jpg", 10, 100, "640 x 480")
    assert db.thumbnail(one.id, photo.id) == JPEG and db.thumbnail(one.id, top[1].id) == JPEG
    assert db.children(one.id, top[0].id)[0].ext == ""                    # ".hidden" has no extension
    assert [e.name for e, _ in db.search("rome")] == ["Rome"]
    db.close()


def test_entries_of_a_catalog_are_counted_without_importing_it():
    real = importer.CtfCatalog
    FakeCatalog.records_given = two_discs()
    importer.CtfCatalog = FakeCatalog
    try:
        assert importer.count_entries("x.ctf") == 6
    finally:
        importer.CtfCatalog = real


def test_a_huge_import_reports_at_most_once_per_thousandth():
    files = [FileEntry(f"{i}.txt", 1, 100, 0) for i in range(1)]
    folders = [Folder(1, f"f{i}", 1, 100, 0, "", None, files) for i in range(3000)]       # 6000 entries
    said = []
    run_import([FakeDisc("Big", folders=folders)], os.path.join(tempfile.mkdtemp(), "c.gatalog"),
               progress=lambda m, f: said.append(f))
    thousandths = [int(f * 1000) for f in said]
    assert len(thousandths) == len(set(thousandths)) > 900


def test_a_cancelled_or_failed_import_leaves_nothing_behind():
    folder = tempfile.mkdtemp()
    out = os.path.join(folder, "c.gatalog")
    for suffix in ("", "-wal", "-shm"):                     # left over from a crash
        open(out + ".partial" + suffix, "wb").close()
    stop = threading.Event()
    stop.set()
    for records, how, error in ((two_discs(), {"cancel": stop}, importer.Cancelled),
                                ([FakeDisc("Bad", root=[None])], {}, AttributeError)):
        try:
            run_import(records, out, **how)
        except error:
            pass
        else:
            raise AssertionError("imported")
        assert os.listdir(folder) == []


def test_an_existing_catalog_is_not_overwritten():
    out = os.path.join(tempfile.mkdtemp(), "c.gatalog")
    open(out, "wb").write(b"mine")
    try:
        run_import([], out)
    except FileExistsError:
        pass
    else:
        raise AssertionError("overwrote")
    assert open(out, "rb").read() == b"mine"


def test_jpeg_size_is_read_from_the_frame_header():
    assert jpeg_size(JPEG) == (192, 128)
    assert jpeg_size(b"\xff\xd8 not a frame at all") is None
    assert jpeg_size(b"\xff\xd8") is None


def test_folders_any_depth_down_and_entries_with_nothing_known():
    levels = [Folder(n, f"level{n}", 0, None, 0, "", None, []) for n in (1, 2, 3, 2)]
    out = os.path.join(tempfile.mkdtemp(), "c.gatalog")
    bare = FileEntry("bare", None, None, None, "", b"not a jpeg")
    run_import([FakeDisc("Deep", root=[bare], folders=levels)], out)
    db = CatalogDB.open(out)
    disc = db.discs()[0]
    found = {e.name: e for e, _ in db.search("level")}
    assert [p.name for p in db.path_of(found["level3"].id)] == ["level1", "level2", "level3"]
    entry = db.search("bare")[0][0]
    assert (entry.size, entry.mtime, entry.info) == (0, None, "")
    assert db.thumbnail(disc.id, entry.id) == b"not a jpeg"
    db.close()


if __name__ == "__main__":
    for _name, _test in list(globals().items()):
        if _name.startswith("test_"):
            _test()
    print("OK")
