"""Catalog store and folder scan, checked through the same calls the app makes."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from gatalog.db import CatalogDB, delete_catalog_files, new_unsaved_path, write_copy  # noqa: E402
from gatalog.importer import scan_folder  # noqa: E402


def make_tree(root):
    for rel, data in (("Photos/Italy/a.jpg", b"x" * 100), ("Photos/b.txt", b"hello"), ("readme.md", b"r")):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)


def test_scan_browse_search_remove():
    tmp = tempfile.mkdtemp()
    make_tree(os.path.join(tmp, "disc"))
    db = CatalogDB.create(os.path.join(tmp, "c.gatalog"), "Test")
    disc_id = scan_folder(db, os.path.join(tmp, "disc"), "My disc", thumbnails=False)
    d = db.disc(disc_id)
    assert (d.name, d.file_count, d.folder_count, d.used_bytes) == ("My disc", 3, 2, 106)
    top = db.children(disc_id, None)
    assert [(e.name, e.is_dir) for e in top] == [("Photos", True), ("readme.md", False)]
    assert top[0].size == 105
    assert [e.name for e in db.children(disc_id, top[0].id)] == ["Italy", "b.txt"]
    assert [e.name for e, _ in db.search("ital")] == ["Italy"]          # substring, case-insensitive
    assert [e.name for e, _ in db.search("md")] == ["readme.md"]        # under 3 chars: LIKE path
    assert [e.name for e in db.path_of(db.children(disc_id, top[0].id)[0].id)] == ["Photos", "Italy"]
    db.remove_disc(disc_id)
    assert db.totals() == (0, 0, 0) and db.search("ital") == []
    db.close()


def test_vacuum_copy_is_a_complete_catalog():
    """What the Save button does: a consistent copy that opens with the same discs, entries and thumbnails."""
    tmp = tempfile.mkdtemp()
    make_tree(os.path.join(tmp, "disc"))
    db = CatalogDB.create(os.path.join(tmp, "c.gatalog"), "Test")
    disc_id = scan_folder(db, os.path.join(tmp, "disc"), "My disc", thumbnails=False)
    db.conn.execute("VACUUM INTO ?", (os.path.join(tmp, "copy.gatalog"),))
    copy = CatalogDB.open(os.path.join(tmp, "copy.gatalog"))
    assert copy.name == "Test" and copy.totals() == db.totals()
    assert [e.name for e in copy.children(disc_id, None)] == ["Photos", "readme.md"]
    assert [e.name for e, _ in copy.search("ital")] == ["Italy"]
    copy.close()
    db.close()


def test_unsaved_catalog_is_saved_by_writing_a_copy():
    """New and imported catalogs live in a temporary file until Save picks where they go."""
    os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp()
    a, b = new_unsaved_path("Untitled"), new_unsaved_path("Untitled")
    assert a != b and a.startswith(os.environ["XDG_CACHE_HOME"]) and not os.path.exists(a)
    db = CatalogDB.create(a, "Untitled")
    db.set_meta("source", "new")
    db.close()
    dest = os.path.join(tempfile.mkdtemp(), "mine.gatalog")
    write_copy(a, dest)
    delete_catalog_files(a)
    assert not os.path.exists(a) and not os.path.exists(a + "-wal")
    kept = CatalogDB.open(dest)
    assert kept.name == "Untitled" and kept.get_meta("source") == "new"
    kept.close()
    assert not os.path.exists(dest + ".partial")


def test_open_rejects_foreign_file():
    path = os.path.join(tempfile.mkdtemp(), "x.gatalog")
    open(path, "wb").write(b"not a database")
    try:
        CatalogDB.open(path)
    except ValueError:
        return
    raise AssertionError("opened a non-catalog")


if __name__ == "__main__":
    test_scan_browse_search_remove()
    test_vacuum_copy_is_a_complete_catalog()
    test_unsaved_catalog_is_saved_by_writing_a_copy()
    test_open_rejects_foreign_file()
    print("OK")
