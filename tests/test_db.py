"""Catalog store and folder scan, checked through the same calls the app makes."""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from gatalog.db import CatalogDB, delete_catalog_files, new_unsaved_path, write_copy  # noqa: E402
from gatalog.importer import scan_folder, update_disc  # noqa: E402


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


def test_numbers_in_names_are_ordered_by_value():
    tmp = tempfile.mkdtemp()
    names = ["My Pictures", "my pictures 2", "My Pictures 3", "My Pictures 10", "My Pictures 11"]
    for name in names:
        os.makedirs(os.path.join(tmp, "disc", name))
    db = CatalogDB.create(os.path.join(tmp, "c.gatalog"), "Test")
    for name in reversed(names):
        scan_folder(db, os.path.join(tmp, "disc"), name, thumbnails=False)
    assert [d.name for d in db.discs()] == names
    first = db.discs()[0].id
    assert [e.name for e in db.children(first, None)] == names
    assert [e.name for e, _ in db.tree_children(first, None)] == names
    found = [e.name for e, _ in db.search("pictures")]
    assert found == [n for n in names for _ in names]          # one hit on each disc
    db.close()


def test_scan_makes_thumbnails_of_whatever_the_loaders_read():
    """AVIF stands for the formats added by a loader; it is the HEIF one that can also write."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib
    tmp = tempfile.mkdtemp()
    os.makedirs(os.path.join(tmp, "disc"))
    picture = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    picture.fill(0x336699ff)
    kinds = ["png", "tiff", "bmp"]
    for kind in kinds:
        picture.savev(os.path.join(tmp, "disc", "a." + kind), kind, [], [])
    try:        # not every loader that says it writes AVIF can (CI's cannot)
        picture.savev(os.path.join(tmp, "disc", "a.avif"), "avif", [], [])
        kinds.append("avif")
    except GLib.Error:
        if os.path.exists(os.path.join(tmp, "disc", "a.avif")):
            os.remove(os.path.join(tmp, "disc", "a.avif"))
    db = CatalogDB.create(os.path.join(tmp, "c.gatalog"), "Test")
    disc_id = scan_folder(db, os.path.join(tmp, "disc"), "My disc")
    assert {e.ext for e in db.children(disc_id, None) if e.has_thumb} == set(kinds)
    db.close()


def test_update_adds_only_what_is_missing_and_replace_starts_over():
    from gi.repository import GdkPixbuf
    tmp = tempfile.mkdtemp()
    root = os.path.join(tmp, "disc")
    make_tree(root)
    picture = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    picture.fill(0x336699ff)
    picture.savev(os.path.join(root, "Photos", "old.png"), "png", [], [])
    db = CatalogDB.create(os.path.join(tmp, "c.gatalog"), "Test")
    disc_id = scan_folder(db, root, "My disc", thumbnails=False)
    db.conn.execute("UPDATE disc SET grp='Trips', comment='Summer' WHERE id=?", (disc_id,))
    db.conn.execute("UPDATE entry SET info='kept' WHERE name='old.png'")
    db.conn.commit()
    before = db.disc(disc_id)

    os.remove(os.path.join(root, "readme.md"))                              # gone from the disc
    os.makedirs(os.path.join(root, "Photos", "New"))
    picture.savev(os.path.join(root, "Photos", "New", "new.png"), "png", [], [])
    size = os.path.getsize(os.path.join(root, "Photos", "New", "new.png"))
    for _ in range(2):                                                      # a second update finds nothing more
        update_disc(db, disc_id, root)
        d = db.disc(disc_id)
        assert (d.file_count, d.folder_count, d.used_bytes) == (before.file_count + 1, 3, before.used_bytes + size)
        top = db.children(disc_id, None)
        assert [e.name for e in top] == ["Photos", "readme.md"]
        assert top[0].size == before.used_bytes - 1 + size
        found = {e.name: e for e, _ in db.search("png")}
        assert sorted(found) == ["new.png", "old.png"] and len(db.search("png")) == 2
        assert all(e.has_thumb and db.thumbnail(disc_id, e.id) for e in found.values())
        assert found["old.png"].info == "kept"

    new_id = scan_folder(db, root, "My disc", replace=disc_id)
    d = db.disc(new_id)
    assert [x.id for x in db.discs()] == [new_id] and (d.grp, d.comment) == ("Trips", "Summer")
    assert [e.name for e in db.children(new_id, None)] == ["Photos"]
    assert db.search("readme") == [] and len(db.search("png")) == 2
    try:
        scan_folder(db, os.path.join(tmp, "nothing there"), "My disc", replace=new_id)
    except OSError:
        pass
    else:
        raise AssertionError("replaced a disc with an unreadable one")
    assert [x.id for x in db.discs()] == [new_id] and len(db.search("png")) == 2
    db.close()


def test_open_rejects_foreign_file():
    path = os.path.join(tempfile.mkdtemp(), "x.gatalog")
    open(path, "wb").write(b"not a database")
    try:
        CatalogDB.open(path)
    except ValueError:
        return
    raise AssertionError("opened a non-catalog")


def test_a_catalog_without_a_name_goes_by_its_file_name():
    path = os.path.join(tempfile.mkdtemp(), "shelf.box.gatalog")
    db = CatalogDB.create(path, "")
    assert db.name == "shelf.box" and db.get_meta("name") == "shelf.box"
    db.set_meta("name", "")
    assert db.name == "shelf.box"
    db.close()


def test_a_catalog_of_a_newer_version_says_so():
    path = os.path.join(tempfile.mkdtemp(), "c.gatalog")
    CatalogDB.create(path, "c").close()
    for version, newer in ((99, True), (0, False)):
        conn = sqlite3.connect(path)
        conn.execute(f"PRAGMA user_version={version}")
        conn.close()
        try:
            CatalogDB.open(path)
        except ValueError as e:
            assert ("newer Gatalog" in str(e)) == newer
        else:
            raise AssertionError("opened another version")


def test_unsaved_file_names_are_safe():
    os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp()
    for stem, start in (("a/b: c_d.e-f", "a_b_ c_d.e-f-"), ("   ", "catalog-")):
        assert os.path.basename(new_unsaved_path(stem)).startswith(start)


def test_scan_details():
    """What is stored about a scanned disc besides its names."""
    from gi.repository import GdkPixbuf
    tmp = tempfile.mkdtemp()
    root = os.path.join(tmp, "disc")
    os.makedirs(os.path.join(root, "sub"))
    GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200).savev(os.path.join(root, "a.png"), "png",
                                                                            [], [])
    os.symlink(os.path.join(root, "sub"), os.path.join(root, "link"))
    for i in range(100):
        open(os.path.join(root, "sub", f"{i}.txt"), "wb").close()
    db = CatalogDB.create(os.path.join(tmp, "c.gatalog"), "Test")
    said = []
    disc_id = scan_folder(db, root, "My disc", progress=lambda m, f: said.append((m, f)))
    assert said == [("Counting files, 100 so far", -1), ("Scanning a.png", 0)]     # then the one picture
    assert db.disc(disc_id).label == "My disc"
    top = {e.name: e for e in db.children(disc_id, None)}
    assert not top["link"].is_dir and top["link"].size == os.lstat(os.path.join(root, "link")).st_size
    row = db.conn.execute(f"SELECT mime, w, h FROM thumb_{disc_id} WHERE entry_id=?", (top["a.png"].id,)).fetchone()
    assert row == ("image/webp", 160, 100)
    assert db.thumbnail(disc_id, top["a.png"].id)[8:12] == b"WEBP"
    db.close()


def test_scan_reads_the_pictures_in_disc_order_and_reports_each():
    """The order of the file numbers stands for the order on the disc."""
    from gi.repository import GdkPixbuf
    tmp = tempfile.mkdtemp()
    root = os.path.join(tmp, "disc")
    os.makedirs(os.path.join(root, "sub"))
    names = ["z.png", os.path.join("sub", "m.png"), "a.png", "b.png"]
    for name in names:
        GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 20).savev(os.path.join(root, name), "png",
                                                                              [], [])
    open(os.path.join(root, "notes.txt"), "wb").close()
    on_disc = sorted(names, key=lambda n: os.stat(os.path.join(root, n)).st_ino)
    db = CatalogDB.create(os.path.join(tmp, "c.gatalog"), "Test")
    said = []
    disc_id = scan_folder(db, root, "d", progress=lambda m, f: said.append((m, f)))
    assert said == [(f"Scanning {os.path.basename(n)}", i / 4) for i, n in enumerate(on_disc)]
    assert all(e.has_thumb for e in db.children(disc_id, None) if e.name.endswith(".png"))
    db.close()


if __name__ == "__main__":
    test_scan_reads_the_pictures_in_disc_order_and_reports_each()
    test_scan_browse_search_remove()
    test_vacuum_copy_is_a_complete_catalog()
    test_unsaved_catalog_is_saved_by_writing_a_copy()
    test_numbers_in_names_are_ordered_by_value()
    test_scan_makes_thumbnails_of_whatever_the_loaders_read()
    test_update_adds_only_what_is_missing_and_replace_starts_over()
    test_open_rejects_foreign_file()
    test_a_catalog_without_a_name_goes_by_its_file_name()
    test_a_catalog_of_a_newer_version_says_so()
    test_unsaved_file_names_are_safe()
    test_scan_details()
    print("OK")
