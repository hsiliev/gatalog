"""What the window shows (rows, path bar, status line, properties, save names), checked without any GTK widget."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from gatalog import drives, model  # noqa: E402
from gatalog.model import Cat, Node  # noqa: E402
from sample_catalog import make_catalog  # noqa: E402


def open_cat(**kw):
    db, ids = make_catalog(tempfile.mkdtemp())
    return Cat(db.path, db, **kw), ids


def names(nodes):
    return [(n.kind, n.name) for n in nodes]


def walk(cat, *wanted):
    node = Node("catalog", cat)
    for name in wanted:
        node = next(n for n in model.children_of(node) if n.name == name)
    return node


def test_labels_mark_unsaved_catalogs():
    cat, _ = open_cat()
    assert cat.label == "Sample"
    cat.saved = False
    assert cat.label == "Sample (unsaved)"


def test_children_of_each_level():
    cat, _ = open_cat()
    assert names(model.children_of(Node("catalog", cat))) == [("disc", "Loose"), ("group", "Trips")]
    assert names(model.children_of(walk(cat, "Trips"))) == [("disc", "Italy 2019")]
    assert names(model.children_of(walk(cat, "Trips", "Italy 2019"))) == [("dir", "Photos"), ("file", "readme.md")]
    assert names(model.children_of(walk(cat, "Trips", "Italy 2019", "Photos"))) == [("dir", "Rome"), ("file", "b.txt")]


def test_parent_of_walks_back_to_the_catalog():
    cat, _ = open_cat()
    node = walk(cat, "Trips", "Italy 2019", "Photos", "Rome", "a.jpg")
    seen = []
    while node is not None:
        seen.append((node.kind, node.name))
        node = model.parent_of(node)
    assert seen == [("file", "a.jpg"), ("dir", "Rome"), ("dir", "Photos"), ("disc", "Italy 2019"), ("group", "Trips"),
                    ("catalog", "Sample")]
    assert model.parent_of(walk(cat, "Loose")).kind == "catalog"


def test_path_chain():
    cat, _ = open_cat()
    assert model.chain_of(None) == []
    rome = walk(cat, "Trips", "Italy 2019", "Photos", "Rome")
    assert [n.name for n in model.chain_of(rome)] == ["Sample", "Trips", "Italy 2019", "Photos", "Rome"]
    assert [n.name for n in model.chain_of(walk(cat, "Trips"))] == ["Sample", "Trips"]
    assert [n.name for n in model.chain_of(walk(cat, "Loose"))] == ["Sample", "Loose"]


def test_path_chain_uses_the_current_catalog_name():
    cat, _ = open_cat()
    node = Node("catalog", cat, name="Sample")
    cat.db.set_meta("name", "Holidays")
    assert [n.name for n in model.chain_of(node)] == ["Holidays"]


def test_row_texts():
    cat, _ = open_cat()
    group = model.row_of(walk(cat, "Trips"))
    assert (group.size, group.type, group.details, group.icon) == ("1 discs", "Group", "", "folder")
    disc = model.row_of(walk(cat, "Trips", "Italy 2019"))
    assert (disc.type, disc.details, disc.icon, disc.bytes) == ("Disc", "3 files · ITALY", "media-optical", 106)
    folder = model.row_of(walk(cat, "Trips", "Italy 2019", "Photos"))
    assert (folder.type, folder.icon, folder.bytes) == ("Folder", "folder", 105)
    photo = model.row_of(walk(cat, "Trips", "Italy 2019", "Photos", "Rome", "a.jpg"))
    assert (photo.type, photo.details, photo.icon, photo.bytes) == ("JPG file", "640 x 480", None, 100)
    plain = model.row_of(walk(cat, "Loose", "noext"))
    assert (plain.type, plain.details) == ("File", "")


def test_totals_of_a_group_and_disc_labels():
    cat, ids = open_cat()
    cat.db.conn.execute("UPDATE disc SET grp='Trips', label=name WHERE id=?", (ids["Loose"],))
    group = walk(cat, "Trips")
    assert model.row_of(group).size == "2 discs" and model.row_of(group).bytes == 0
    assert dict(model.properties(group).rows)["Used"] == "107 bytes"
    disc = walk(cat, "Trips", "Loose")
    assert model.row_of(disc).details == "1 files"          # a label equal to the name is not repeated
    assert model.row_of(disc).modified == model.format_time(disc.disc.scanned_at, True) != ""
    assert dict(model.properties(disc).rows)["Group"] == "Trips"
    cat.db.conn.execute("UPDATE disc SET used_bytes=NULL")
    empty = walk(cat, "Trips", "Loose")
    assert model.row_of(empty).bytes == 0 and model.human_size(None) == "0 bytes"


def test_status_line():
    cat, _ = open_cat()
    assert model.status_text(None, [], 0) == ""
    assert model.status_text(Node("catalog", cat), [], 2) == "2 discs, 4 files, 107 bytes in Sample"
    assert model.status_text(walk(cat, "Trips"), [], 1) == "1 items"
    assert model.status_text(walk(cat, "Trips", "Italy 2019"), [], 2) == "1 folders, 1 files (1 byte)"
    rome = walk(cat, "Trips", "Italy 2019", "Photos", "Rome")
    photo = walk(cat, "Trips", "Italy 2019", "Photos", "Rome", "a.jpg")
    assert model.status_text(rome, [photo], 1) == "1 selected (100 bytes)"
    assert model.status_text(rome, [rome], 1) == "1 selected"


def test_search_finds_names_in_every_open_catalog():
    cat, _ = open_cat()
    found, text = model.search([cat], "rome")
    assert names(found) == [("dir", "Rome")] and text == "1 matches"
    assert found[0].note == "Sample / Italy 2019" and found[0].group == "Trips"
    found, text = model.search([cat], "a", limit=1)
    assert len(found) == 1 and text == "1 matches (first 1 per catalog)"


def test_properties_of_each_kind():
    cat, _ = open_cat()
    props = lambda *p: dict(model.properties(walk(cat, *p)).rows)  # noqa: E731
    top = props()
    assert (top["Name"], top["Discs"], top["Files"], top["Source"]) == ("Sample", "2", "4", "created here")
    assert "Owner" not in top
    cat.db.set_meta("user", "me")
    assert props()["Owner"] == "me"
    assert props("Trips") == {"Group": "Trips", "Discs": "1", "Files": "3", "Used": "106 bytes"}
    disc = model.properties(walk(cat, "Trips", "Italy 2019"))
    assert dict(disc.rows)["Source"].startswith("scanned from ") and disc.info == "Summer"
    assert dict(model.properties(walk(cat, "Loose")).rows)["Source"] == "imported from WhereIsIt"
    photo = model.properties(walk(cat, "Trips", "Italy 2019", "Photos", "Rome", "a.jpg"))
    assert dict(photo.rows)["Where"] == "Italy 2019 / Photos/Rome/a.jpg"
    assert dict(photo.rows)["Size"] == "100 bytes (100 bytes)"
    assert photo.info == "640 x 480" and photo.thumb.startswith(b"\x89PNG")
    top_file = model.properties(walk(cat, "Trips", "Italy 2019", "readme.md"))
    assert dict(top_file.rows)["Where"] == "Italy 2019" and top_file.thumb is None
    assert dict(model.properties(walk(cat, "Trips", "Italy 2019", "Photos")).rows)["Type"] == "Folder"


def test_empty_property_values_are_left_out():
    cat, _ = open_cat()
    assert all(v for _k, v in model.properties(walk(cat, "Loose")).rows)


def test_where_a_save_starts():
    cat, _ = open_cat()
    home = os.path.expanduser("~")
    assert model.save_suggestion(cat, []) == (home, "Sample copy.gatalog")
    assert model.save_suggestion(cat, ["/x/other.gatalog"]) == ("/x", "Sample copy.gatalog")
    cat.saved, cat.source_dir = False, tempfile.mkdtemp()
    assert model.save_suggestion(cat, ["/x/other.gatalog"]) == (cat.source_dir, "Sample.gatalog")


def test_destination_gets_the_extension_and_must_not_be_open():
    assert model.destination("/a/b", []) == "/a/b.gatalog"
    assert model.destination("/a/b.gatalog", []) == "/a/b.gatalog"
    try:
        model.destination("/a/b", ["/a/b.gatalog"])
    except ValueError as e:
        assert "open catalog" in str(e)
    else:
        raise AssertionError("accepted an open catalog")


def test_times():
    assert model.format_time(None) == "" and model.format_time(0) == ""
    assert model.format_time(86400 + 3660) == "1970-01-02 01:01"
    assert model.format_time(86400 + 3660, True) == "1970-01-02"


def test_thumbnails_are_turned_by_the_orientation_in_the_note():
    def note(size, orientation):
        return f"{size}, 16.7 million colors (24 bit)\r\nOrientation: {orientation}\r\nFlash Used: No"

    ccw, cw = "90 deg Counter-Clockwise", "90 deg Clockwise"
    assert model.thumbnail_turn(note("6000 x 4000", ccw), 192, 128) == 90
    assert model.thumbnail_turn(note("6000 x 4000", cw), 192, 128) == 270
    assert model.thumbnail_turn(note("4000 x 6000", ccw), 192, 128) == 270
    assert model.thumbnail_turn(note("4000 x 6000", cw), 192, 128) == 90
    assert model.thumbnail_turn(note("6000 x 4000", ccw), 128, 192) == 0          # already turned
    assert model.thumbnail_turn(note("6000 x 4000", "Upsidedown"), 192, 128) == 180
    assert model.thumbnail_turn(note("6000 x 4000", "Normal"), 192, 128) == 0
    assert model.thumbnail_turn("", 192, 128) == 0


def test_a_square_is_not_taken_for_a_sideways_or_a_portrait_picture():
    note = "6000 x 6000, 16.7 million colors (24 bit)\r\nOrientation: 90 deg Counter-Clockwise"
    assert model.thumbnail_turn(note, 128, 128) == 0
    assert model.thumbnail_turn(note, 192, 128) == 90


def test_a_group_counts_a_disc_of_unknown_size_as_empty():
    cat, ids = open_cat()
    cat.db.conn.execute("UPDATE disc SET used_bytes=NULL WHERE id=?", (ids["Italy 2019"],))
    assert dict(model.properties(model.group_node(cat, "Trips")).rows)["Used"] == model.human_size(0)


def test_the_disc_a_scan_is_probably_a_new_reading_of():
    cat, ids = open_cat()
    italy = ids["Italy 2019"]
    assert model.matching_disc(cat, "italy 2019").id == italy              # by name, whatever the capitals
    assert model.matching_disc(cat, "Other", label="ITALY").id == italy    # a drive: by volume label
    assert model.matching_disc(cat, "Loose", label="ITALY").id == ids["Loose"]          # the name counts first
    assert model.matching_disc(cat, "Other") is None and model.matching_disc(cat, "Other", label="NONE") is None
    cat.db.conn.execute("UPDATE disc SET name='Loose' WHERE id=?", (italy,))
    for chosen in (italy, ids["Loose"]):                                    # of two alike, the selected one
        assert model.matching_disc(cat, "Loose", selected=chosen).id == chosen


def test_a_disc_label_keeps_its_spaces():
    props = "ID_CDROM_MEDIA=1\nID_FS_LABEL=My_Pictures_27\nID_FS_LABEL_ENC=My\\x20Pictures\\x2027\n"
    assert drives.parse_media(props).label == "My Pictures 27"
    assert drives.parse_media("ID_CDROM_MEDIA=1\nID_FS_LABEL_ENC=Снимки\\x20\\x26\\x20_1\n").label == "Снимки & _1"
    assert drives.parse_media("ID_CDROM_MEDIA=1\nID_FS_LABEL=PLAIN\n").label == "PLAIN"


def test_a_disc_scanned_with_underscores_for_spaces_is_still_recognised():
    cat, ids = open_cat()
    cat.db.conn.execute("UPDATE disc SET label='My_Pictures_27' WHERE id=?", (ids["Loose"],))
    assert model.matching_disc(cat, "My Pictures 27", label="My Pictures 27").id == ids["Loose"]


if __name__ == "__main__":
    for _name, _test in list(globals().items()):
        if _name.startswith("test_"):
            _test()
    print("OK")
