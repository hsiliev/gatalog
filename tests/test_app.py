"""The window, used the way a person uses it. Needs a display (CI: xvfb-run; headless: GDK_BACKEND=broadway)."""
import os
import tempfile
import threading

import ui_harness as ui
from gatalog import app as application
from gatalog import drives, model
from gatalog.jobs import Cancelled as JobCancelled
from gatalog.db import sort_key
from gatalog.jobs import check
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
from sample_catalog import make_catalog, write_tree


def sample():
    db, _ = make_catalog(tempfile.mkdtemp())
    db.close()
    return db.path


def open_disc(win):
    """Go to the "Italy 2019" disc through the group, as by double clicks."""
    win.content.activate(win.content.names().index("Trips"))
    win.content.activate(0)
    ui.pump()


def act(win, name):
    win.actions[name].activate(None)
    ui.pump()


def enabled(win, name):
    return win.actions[name].get_enabled()


def test_start_screen_without_catalogs():
    win, _ = ui.window()
    assert win.stack.get_visible_child_name() == "ready"
    assert not enabled(win, "back") and not enabled(win, "save") and enabled(win, "scan")
    assert "Your disc catalogs" in ui.labels(win.stack)


def test_opening_shows_the_catalog_in_tree_and_content():
    win, _ = ui.window(sample())
    assert win.stack.get_visible_child_name() == "browser"
    assert win.content.names() == ["Loose", "Trips"]
    assert win.sidebar.labels() == ["Sample"]
    assert win.pathbar_labels() == ["Sample"]
    assert win.status.get_label() == "2 discs, 4 files, 107 bytes in Sample"
    assert {"Loose", "Trips"} <= set(ui.labels(win.content.widget))
    assert "Sample" in ui.labels(win.sidebar.widget)
    assert enabled(win, "back") and not enabled(win, "save")


def test_opening_twice_keeps_one_catalog_and_bad_files_are_reported():
    path = sample()
    win, person = ui.window(path, path)
    assert len(win.cats) == 1
    bad = os.path.join(ui.HOME, "bad.gatalog")
    open(bad, "wb").write(b"no")
    assert win.open_catalog(bad) is None and person.asked[-1][0] == "error"
    assert win.open_catalog(bad, quiet=True) is None and len(person.asked) == 1


def test_navigation_path_bar_back_forward_up():
    win, _ = ui.window(sample())
    open_disc(win)
    assert win.content.names() == ["Photos", "readme.md"]
    assert win.pathbar_labels() == ["Sample", "Trips", "Italy 2019"]
    assert win.sidebar.labels() == ["Sample", "Loose", "Trips", "Italy 2019"]
    win.content.activate(0)
    win.content.activate(0)
    ui.pump()
    assert win.pathbar_labels() == ["Sample", "Trips", "Italy 2019", "Photos", "Rome"]
    assert win.sidebar.labels()[-2:] == ["Photos", "Rome"]
    act(win, "back")
    assert win.content.names() == ["Rome", "b.txt"]
    act(win, "forward")
    assert win.content.names() == ["a.jpg"]
    act(win, "up")
    assert win.content.names() == ["Rome", "b.txt"]
    win.pathbar_buttons()[0].emit("clicked")
    ui.pump()
    assert win.content.names() == ["Loose", "Trips"]
    act(win, "up")
    assert win.pathbar_labels() == ["Sample"]


def test_choosing_in_the_tree_shows_that_folder():
    win, _ = ui.window(sample())
    open_disc(win)
    win.sidebar.select_position(1)
    ui.pump()
    assert win.pathbar_labels() == ["Sample", "Loose"] and win.content.names() == ["noext"]


def test_selection_is_summed_in_the_status_line():
    win, _ = ui.window(sample())
    open_disc(win)
    win.content.select([0, 1])
    assert win.status.get_label() == "2 selected (1 byte)"
    win.content.select([])
    assert win.status.get_label() == "1 folders, 1 files (1 byte)"


def test_list_view_sorts_and_is_remembered():
    win, _ = ui.window(sample())
    open_disc(win)
    win.btn_list.set_active(True)
    ui.pump()
    assert win.prefs.list_view and not win.zoom.get_sensitive()
    assert {"Photos", "Folder", "MD file"} <= set(ui.labels(win.content.widget))
    columns = win.content.columns
    win.content.columnview.sort_by_column(columns["Size"], Gtk.SortType.ASCENDING)
    assert win.content.names() == ["readme.md", "Photos"]
    for title in columns:
        win.content.columnview.sort_by_column(columns[title], Gtk.SortType.DESCENDING)
        assert sorted(win.content.names()) == ["Photos", "readme.md"]
    win.content.columnview.sort_by_column(columns["Name"], Gtk.SortType.DESCENDING)
    assert win.content.names() == ["readme.md", "Photos"]
    win.content.activate(1)
    ui.pump()
    # still sorted by name, downwards, in the order names are listed in
    assert win.content.names() == sorted(["Rome", "b.txt"], key=sort_key, reverse=True)
    win.btn_icons.set_active(True)
    assert not win.prefs.list_view and win.zoom.get_sensitive()


def test_thumbnails_and_zoom():
    win, _ = ui.window(sample())
    open_disc(win)
    win.content.activate(0)
    win.content.activate(0)
    ui.pump()

    def pictures():
        return [i for i in ui.widgets(win.content.widget, Gtk.Image) if i.get_mapped()]
    assert isinstance(pictures()[0].get_paintable(), Gdk.Texture) and pictures()[0].get_pixel_size() == 64
    win.zoom.set_value(128)
    ui.pump(lambda: pictures()[0].get_pixel_size() == 128, 2)
    assert win.prefs.zoom == 128 and pictures()[0].get_pixel_size() == 128
    assert win.on_scroll_zoom(Gdk.ModifierType.CONTROL_MASK, -1) and win.zoom.get_value() == 136
    assert win.on_scroll_zoom(Gdk.ModifierType.CONTROL_MASK, 1) and win.zoom.get_value() == 128
    assert win.on_scroll_zoom(Gdk.ModifierType.CONTROL_MASK, 0) and win.zoom.get_value() == 128
    assert not win.on_scroll_zoom(Gdk.ModifierType(0), -1)


def test_scanned_images_show_their_thumbnail():
    """Real scan, real WebP thumbnail, shown by GTK."""
    folder = tempfile.mkdtemp()
    pixels = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 400, 200)
    pixels.fill(0x336699ff)
    pixels.savev(os.path.join(folder, "big.png"), "png", [], [])
    win, person = ui.window()
    person.queue = [folder, "Pictures"]
    act(win, "scan")
    saved_to(win)
    image = next(i for i in ui.widgets(win.content.widget, Gtk.Image) if i.get_mapped())
    assert (image.get_paintable().get_width(), image.get_paintable().get_height()) == (160, 80)


def test_search_and_show_in_folder():
    win, _ = ui.window(sample())
    act(win, "find")
    win.search.set_text("rome")
    ui.pump(lambda: win.content.names() == ["Rome"], 2)
    assert win.content.names() == ["Rome"] and win.status.get_label() == "1 matches"
    assert win.target_btn.get_visible() and not win.target_btn.get_sensitive()
    win.content.select([0])
    assert win.target_btn.get_sensitive()
    win.target_btn.emit("clicked")
    ui.pump()
    assert win.pathbar_labels() == ["Sample", "Trips", "Italy 2019", "Photos"]
    assert win.search.get_text() == "" and not win.target_btn.get_visible()
    win.search.set_text("noext")
    ui.pump(lambda: win.content.names() == ["noext"], 2)
    win.search.emit("stop-search")
    ui.pump()
    assert win.search.get_text() == "" and win.content.names() == ["Rome", "b.txt"]


def test_properties_of_the_selection_or_the_folder():
    win, person = ui.window(sample())
    act(win, "properties")
    assert dict(person.asked[-1][1].rows)["Name"] == "Sample"
    open_disc(win)
    win.content.select([1])
    act(win, "properties")
    assert dict(person.asked[-1][1].rows)["Name"] == "readme.md"
    win.content.activate(1)
    assert len(person.asked) == 3


def menu(win, node):
    return {text: fn for text, fn in win.menu_entries([node])}


def test_context_menu_entries():
    win, _ = ui.window(sample())
    cat_node = win.node
    assert list(menu(win, cat_node)) == ["Open", "Properties", "Rename catalog…", "Close catalog"]
    open_disc(win)
    assert list(menu(win, win.node)) == ["Open", "Properties", "Remove disc from catalog…"]
    assert list(menu(win, win.content.node_at(1))) == ["Properties"]
    assert win.menu_entries([]) == []
    menu(win, win.content.node_at(0))["Open"]()
    assert win.pathbar_labels()[-1] == "Photos"


def test_right_click_opens_a_menu():
    win, _ = ui.window(sample())
    for view in (win.content.widget, win.sidebar.widget):
        cell = next(w for w in ui.widgets(view, Gtk.Label) if w.get_mapped())
        click = next(c for w in (cell, cell.get_parent(), cell.get_parent().get_parent())
                     for c in [w.observe_controllers().get_item(i) for i in range(w.observe_controllers().get_n_items())]
                     if isinstance(c, Gtk.GestureClick) and c.get_button() == 3)
        click.emit("pressed", 1, 2.0, 2.0)
        ui.pump()
        popups = [p for p in ui.widgets(win, Gtk.PopoverMenu) if p.get_visible()]
        assert popups, "no menu"
        popups[-1].popdown()
        ui.pump()
        assert not [p for p in ui.widgets(win, Gtk.PopoverMenu) if p.get_parent() is not None and p.get_visible()]


def test_rename():
    win, person = ui.window(sample())
    person.queue = ["Holidays"]
    menu(win, win.node)["Rename catalog…"]()
    ui.pump()
    assert win.sidebar.labels() == ["Holidays"] and win.pathbar_labels() == ["Holidays"]
    person.queue = ["Holidays"]
    menu(win, win.node)["Rename catalog…"]()
    assert win.cats[0].name == "Holidays"


def test_remove_disc_asks_first():
    win, person = ui.window(sample())
    open_disc(win)
    remove = menu(win, win.node)["Remove disc from catalog…"]
    person.queue = [0]
    remove()
    assert win.cats[0].db.totals()[0] == 2
    person.queue = [1]
    remove()
    ui.pump()
    assert win.cats[0].db.totals()[0] == 1 and win.content.names() == ["Loose"]
    assert "Trips" not in win.sidebar.labels()


def saved_to(win):
    ui.pump(lambda: not win.busy, 5)
    ui.pump()


def test_new_catalog_is_saved_once_a_place_is_chosen():
    win, person = ui.window()
    act(win, "new")
    assert win.cats[0].label == "New catalog (unsaved)" and enabled(win, "save")
    temporary = win.cats[0].path
    act(win, "save")
    assert win.cats[0].path == temporary
    dest = os.path.join(tempfile.mkdtemp(), "mine")
    person.queue = [dest]
    act(win, "save")
    saved_to(win)
    assert win.cats[0].path == dest + ".gatalog" and win.cats[0].saved and not os.path.exists(temporary)
    assert win.sidebar.labels() == ["New catalog"] and not enabled(win, "save")
    assert win.status.get_label() == f"Saved {dest}.gatalog"


def test_save_from_the_menu_copies_a_saved_catalog():
    path = sample()
    win, person = ui.window(path)
    dest = os.path.join(tempfile.mkdtemp(), "copy.gatalog")
    person.queue = [dest]
    act(win, "save-as")
    saved_to(win)
    assert os.path.exists(dest) and win.cats[0].path == path
    person.queue = [path]
    act(win, "save-as")
    assert person.asked[-1][0] == "error"
    person.queue = [os.path.join(ui.HOME, "no", "such", "dir")]
    act(win, "save-as")
    saved_to(win)
    assert person.asked[-1][0] == "error" and "Could not save" in person.asked[-1][1]


def test_closing_an_unsaved_catalog_asks():
    win, person = ui.window()
    act(win, "new")
    temporary = win.cats[0].path
    person.queue = [0]                      # Cancel
    act(win, "close-catalog")
    assert len(win.cats) == 1
    person.queue = [1]                      # Discard
    act(win, "close-catalog")
    assert not win.cats and not os.path.exists(temporary) and win.stack.get_visible_child_name() == "ready"
    act(win, "new")
    dest = os.path.join(tempfile.mkdtemp(), "kept.gatalog")
    person.queue = [2, dest]                # Save…
    act(win, "close-catalog")
    assert not win.cats and os.path.exists(dest)
    act(win, "new")
    person.queue = [2, os.path.join(ui.HOME, "no", "dir", "x")]
    act(win, "close-catalog")
    assert len(win.cats) == 1 and person.asked[-1][0] == "error"


def test_closing_one_of_two_shows_the_other():
    second = sample()
    win, _ = ui.window(sample(), second)
    act(win, "close-catalog")
    assert len(win.cats) == 1 and win.content.names() == ["Loose", "Trips"] and win.sidebar.labels() == ["Sample"]
    assert second not in win.prefs.open_catalogs


def test_quit_asks_about_unsaved_catalogs():
    win, person = ui.window()
    act(win, "new")
    person.queue = [0]
    act(win, "quit")
    assert win.get_visible()
    person.queue = [1]
    act(win, "quit")
    assert not win.get_visible()


def test_open_catalogs_come_back_at_start():
    path = sample()
    ui.window(path)
    again = application.Window(ui.APP)
    assert [c.path for c in again.cats] == [path]
    again.prefs.open_catalogs.append("/no/such.gatalog")
    again.prefs.save()
    third = application.Window(ui.APP)
    assert "/no/such.gatalog" not in third.prefs.open_catalogs


def test_recent_catalogs_on_the_start_screen():
    path = sample()
    win, _ = ui.window(path)
    act(win, "close-catalog")
    assert "Recent catalogs" in ui.labels(win.stack)
    win.recent_list.emit("row-activated", win.recent_list.get_row_at_index(0))
    assert [c.path for c in win.cats] == [path]


def test_open_dialog():
    win, person = ui.window()
    person.queue = [[sample()]]
    act(win, "open")
    assert len(win.cats) == 1


def test_scan_a_folder():
    win, person = ui.window()
    folder = tempfile.mkdtemp()
    write_tree(folder, (("one.txt", b"1"),))
    person.queue = [folder, "Stick"]
    act(win, "scan")
    saved_to(win)
    assert win.pathbar_labels() == ["New catalog", "Stick"] and win.content.names() == ["one.txt"]
    assert win.source_ids[win.source.get_selected()] == "folder"
    person.queue = ["Again"]
    act(win, "scan")
    saved_to(win)
    assert win.cats[0].db.totals()[0] == 2
    write_tree(folder, (("two.txt", b"2"),))
    for answer, discs, names in ((0, 2, ["one.txt"]),                       # cancel
                                 (2, 2, ["one.txt", "two.txt"]),            # update
                                 (3, 2, ["one.txt", "two.txt"]),            # replace
                                 (1, 3, ["one.txt", "two.txt"])):           # add as new
        person.queue = ["Stick", answer]
        act(win, "scan")
        saved_to(win)
        assert "already in" in person.asked[-1][1]
        db = win.cats[0].db
        stick = [d for d in db.discs() if d.name == "Stick"]
        assert db.totals()[0] == discs and [e.name for e in db.children(stick[-1].id, None)] == names
    person.queue = [None]
    act(win, "scan")
    assert win.cats[0].db.totals()[0] == 3


def test_choosing_a_folder_in_the_selector():
    win, person = ui.window()
    folder = tempfile.mkdtemp()
    choose = win.source_ids.index("choose")
    win.source.set_selected(choose)
    assert person.asked[-1][0] == "folder" and win.source_ids[win.source.get_selected()] != "choose"
    person.queue = [folder]
    win.source.set_selected(choose)
    assert win.folder == folder and win.source_ids[win.source.get_selected()] == "folder"


def test_drives_without_a_usable_disc():
    drive = type("Drive", (), {"device": "/dev/none", "name": "Drive"})()
    old = drives.list_drives, drives.inspect
    drives.list_drives = lambda: [drive]
    try:
        for kind, words in (("none", "no disc in Drive"), ("audio", "Audio CDs")):
            drives.inspect = lambda _d, kind=kind: drives.Media(kind=kind)
            win, person = ui.window()
            act(win, "scan")
            assert words in person.asked[-1][1]
    finally:
        drives.list_drives, drives.inspect = old


def test_scan_a_disc_in_a_drive():
    disc = tempfile.mkdtemp()
    write_tree(disc, (("on-disc.txt", b"d"),))
    drive = type("Drive", (), {"device": "/dev/fake", "name": "Drive"})()
    old = drives.list_drives, drives.inspect, drives._run
    drives.list_drives = lambda: [drive]
    drives.inspect = lambda _d: drives.Media("data", "HOLIDAY", disc)
    drives._run = lambda *_a, **_k: "iso9660\n"
    try:
        win, person = ui.window()
        person.queue = ["Holiday"]
        act(win, "scan")
        assert person.asked[-1] == ("text", "HOLIDAY")
        saved_to(win)
        assert win.content.names() == ["on-disc.txt"]
        d = win.cats[0].db.discs()[0]
        assert (d.name, d.label, d.fs) == ("Holiday", "HOLIDAY", "CDFS")
        drives._run = lambda *_a, **_k: (_ for _ in ()).throw(OSError("unreadable"))
        person.queue = ["Broken", 1]                # same volume label: asks first; add as new
        act(win, "scan")
        saved_to(win)
        assert "Scan failed: unreadable" in person.asked[-1][1]
    finally:
        drives.list_drives, drives.inspect, drives._run = old


def test_import_reports_failures():
    win, person = ui.window()
    bad = os.path.join(tempfile.mkdtemp(), "bad.ctf")
    open(bad, "wb").write(b"not a catalog")
    person.queue = [[bad]]
    act(win, "import")
    saved_to(win)
    assert "Import failed" in person.asked[-1][1] and not win.cats


def test_import_opens_the_converted_catalog_as_unsaved():
    old, old_count = application.import_ctf, application.count_entries
    application.count_entries = lambda *_: 1

    def fake(_src, out, _codepage, progress, _cancel):
        progress("Importing", 0.5)
        progress("Reading", -1)
        db, _ = make_catalog(tempfile.mkdtemp())
        db.close()
        os.replace(db.path, out)
    application.import_ctf = fake
    try:
        win, person = ui.window()
        folder = tempfile.mkdtemp()
        person.queue = [[os.path.join(folder, "old.ctf")]]
        act(win, "import")
        saved_to(win)
        assert not win.busy
        assert not win.cats[0].saved and win.cats[0].source_dir == folder
    finally:
        application.import_ctf, application.count_entries = old, old_count


def test_stop_cancels_the_job():
    old, old_count = application.import_ctf, application.count_entries
    application.count_entries = lambda *_: 1

    def slow(_src, _out, _codepage, _progress, cancel):
        cancel.wait(5)
        check(cancel)
    application.import_ctf = slow
    try:
        win, person = ui.window()
        person.queue = [["a.ctf"]]
        act(win, "import")
        assert win.busy and win.stop_btn.get_visible() and not enabled(win, "scan")
        act(win, "import")
        act(win, "scan")
        assert len(person.asked) == 1
        act(win, "stop")
        assert not win.busy and not win.stop_btn.get_visible() and enabled(win, "scan")
        act(win, "stop")
    finally:
        application.import_ctf, application.count_entries = old, old_count


def test_files_given_on_the_command_line():
    from gi.repository import Gio
    path = sample()
    ui.window()
    seen = []
    old = application.Window.import_files
    application.Window.import_files = lambda _self, paths: seen.extend(paths)
    try:
        ui.APP.do_open([Gio.File.new_for_path(path), Gio.File.new_for_path("/x/y.CTF")], 2, "")
        ui.pump()
    finally:
        application.Window.import_files = old
    assert seen == ["/x/y.CTF"] and path in [c.path for c in ui.APP.get_active_window().cats]


def shown(win):
    return win.target_btn.get_visible(), win.target_btn.get_sensitive()


def test_what_is_off_until_it_is_needed():
    win, _ = ui.window()
    assert not win.stop_btn.get_visible() and not win.progress.get_visible() and shown(win) == (False, False)
    act(win, "find")
    assert win.search.get_focus_child() is None
    win.open_catalog(sample())
    ui.pump()
    open_disc(win)
    win.content.select([0])
    assert shown(win) == (False, False)          # selecting without a search offers nothing to show
    act(win, "find")
    assert win.search.get_focus_child() is not None
    win.search.set_text("rome")
    ui.pump(lambda: shown(win)[0], 2)
    win.search.emit("stop-search")
    assert not win.target_btn.get_visible()


def test_path_bar_marks_only_the_current_folder():
    win, _ = ui.window(sample())
    open_disc(win)
    assert [b.get_active() for b in win.pathbar_buttons()] == [False, False, True]


def test_back_after_choosing_in_the_tree():
    win, _ = ui.window(sample())
    open_disc(win)
    win.sidebar.select_position(1)
    ui.pump()
    act(win, "back")
    assert win.pathbar_labels()[-1] == "Italy 2019"


def test_recent_list_is_newest_first_without_repeats():
    first, second = sample(), sample()
    win, _ = ui.window(first, second)
    win.remember(first)
    assert win.prefs.recent[:2] == [first, second] and win.prefs.recent.count(first) == 1


def test_a_broken_catalog_at_start_is_skipped_quietly():
    bad = os.path.join(tempfile.mkdtemp(), "bad.gatalog")
    open(bad, "wb").write(b"no")
    _, person = ui.window()
    prefs = application.Prefs.load()
    prefs.open_catalogs = [bad]
    prefs.save()
    assert not application.Window(ui.APP).cats and person.asked == []


def test_texts_of_the_drive_selector():
    drive = type("Drive", (), {"device": "/dev/fake", "name": "Drive"})()
    old = drives.list_drives, drives.inspect
    drives.list_drives = lambda: [drive]
    try:
        for label, words in (("HOLIDAY", "Drive — HOLIDAY"), ("", "Drive — data disc")):
            drives.inspect = lambda _d, label=label: drives.Media("data", label)
            win, _ = ui.window()
            assert win.source_list.get_string(0) == words
    finally:
        drives.list_drives, drives.inspect = old
    win.use_folder("/tmp/Some Folder/")
    assert win.source_list.get_string(win.source.get_selected()) == "Folder: Some Folder"


def test_drives_are_looked_for_again_when_the_window_comes_back():
    calls = []
    old = drives.list_drives
    try:
        win, _ = ui.window()
        drives.list_drives = lambda: calls.append(1) or []
        win.is_active = lambda: True
        win.on_active_changed()
        assert not calls                         # nothing to scan into on the start screen
        win.open_catalog(sample())
        win.on_active_changed()
        assert calls == [1]
        win.busy = True
        win.on_active_changed()
        win.busy = False
        win.is_active = lambda: False
        win.on_active_changed()
        assert calls == [1]
    finally:
        drives.list_drives = old


def test_suggested_disc_name():
    win, person = ui.window()
    win.scan_source(path="/media/Backups/")
    win.scan_source(path="/")
    assert [a for k, a in person.asked if k == "text"] == ["Backups", "Disc"]


def test_nothing_else_is_saved_or_started_while_busy():
    win, person = ui.window()
    act(win, "new")
    win.set_busy(True, "Working")
    assert not win.ready_box.get_sensitive() and win.status.get_label() == "Working"
    assert not enabled(win, "save") and not enabled(win, "scan") and win.progress.get_visible()
    for fn in (win.on_save, win.on_save_copy, win.on_scan, win.on_import):
        fn()
    assert person.asked == []
    assert win.percent.get_visible() and win.percent.get_label() == ""
    win.set_progress("Half", 0.5)
    assert win.status.get_label() == "Half" and win.progress.get_fraction() == 0.5
    assert win.percent.get_label() == "50%"
    win.set_progress("Unknown", -1)
    assert win.percent.get_label() == ""                       # no number while the total is not known
    win.set_progress("Nearly", 0.999)
    assert win.percent.get_label() == "99%"
    win.set_progress("Over", 2)
    assert win.progress.get_fraction() == 1.0 and win.percent.get_label() == "100%"
    win.set_busy(False)
    assert win.ready_box.get_sensitive() and enabled(win, "save") and not win.progress.get_visible()
    assert not win.percent.get_visible()
    win.set_progress("Late", 0.1)
    assert win.status.get_label() != "Late"


def test_progress_covers_all_imported_files():
    old = application.import_ctf
    seen = []

    def fake(src, out, _codepage, progress, _cancel):
        progress("half", 0.5)
        progress("none", 0)
        progress("unknown", -1)
        db, _ = make_catalog(tempfile.mkdtemp())
        db.close()
        os.replace(db.path, out)
    application.import_ctf = fake
    old_count = application.count_entries
    application.count_entries = lambda path, _codepage: 3 if path.endswith("a.ctf") else 1
    try:
        win, _ = ui.window()
        win.set_progress = lambda text, frac: seen.append((text, frac))
        win.import_files(["/x/a.ctf", "/x/b.ctf"])
        saved_to(win)
        assert seen == [("a.ctf: half", 0.375), ("a.ctf: none", 0.0), ("a.ctf: unknown", -1),
                        ("b.ctf: half", 0.875), ("b.ctf: none", 0.75), ("b.ctf: unknown", -1)]
    finally:
        application.import_ctf, application.count_entries = old, old_count


def test_the_result_of_a_stopped_job_is_ignored():
    win, _ = ui.window()
    release, got = threading.Event(), []
    win.set_busy(True, "one")
    win.run_async(lambda _c: release.wait(5), lambda res, exc: got.append(res))
    win.on_stop()
    release.set()
    ui.pump()
    assert got == [] and not win.busy
    win.run_async(lambda _c: "done", lambda res, exc: got.append(res))
    ui.pump(lambda: got, 2)
    assert got == ["done"]

    def cancelled(_c):
        raise JobCancelled()
    win.set_busy(True, "two")
    win.run_async(cancelled, lambda res, exc: got.append(res))
    ui.pump(lambda: not win.busy, 2)
    assert not win.busy and got == ["done"]


def test_right_click_selects_what_is_under_it():
    win, _ = ui.window(sample())
    seen = []
    win.content.on_menu = lambda nodes, *_: seen.append([n.name for n in nodes])
    win.content.select([0])
    win.content._menu(1, None, 0, 0)
    assert seen == [["Trips"]]
    win.content.select([0, 1])
    win.content._menu(1, None, 0, 0)
    assert seen[-1] == ["Loose", "Trips"]


def test_a_changed_catalog_stays_open_in_the_tree():
    win, _ = ui.window(sample())
    open_disc(win)
    win.sidebar.refresh(win.cats[0])
    ui.pump()
    assert win.sidebar.labels() == ["Sample", "Loose", "Trips"]


def test_preferences_from_the_menu():
    win, person = ui.window()
    act(win, "preferences")
    assert person.asked[-1][0] == "preferences"


def test_rows_that_compare_equal_keep_their_order():
    folder = tempfile.mkdtemp()
    write_tree(folder, (("b.txt", b"1"), ("a.txt", b"1"), ("c.txt", b"1")))
    win, person = ui.window()
    person.queue = [folder, "Same"]
    act(win, "scan")
    saved_to(win)
    win.btn_list.set_active(True)
    for title in ("Size", "Type"):
        for order in (Gtk.SortType.ASCENDING, Gtk.SortType.DESCENDING):
            win.content.columnview.sort_by_column(win.content.columns[title], order)
            assert win.content.names() == ["a.txt", "b.txt", "c.txt"]


def test_back_with_no_history_and_the_catalog_in_use():
    win, _ = ui.window(sample())
    win.back_stack.clear()
    win.go_back()
    win.go_forward()
    win.node = None
    assert win.current_catalog() is win.cats[0]


def test_rescanning_the_selected_of_two_discs_and_forgetting_the_past():
    folder = tempfile.mkdtemp()
    write_tree(folder, (("one.txt", b"1"),))
    win, person = ui.window()
    person.queue = [folder, "Twin"]
    act(win, "scan")
    saved_to(win)
    person.queue = ["Twin", 1]                                  # add as new
    act(win, "scan")
    saved_to(win)
    cat = win.cats[0]
    older, newer = sorted(d.id for d in cat.db.discs())
    write_tree(folder, (("two.txt", b"2"),))
    win.reveal(model.disc_node(cat, cat.db.disc(newer)))
    win.prefs.thumbnails = False
    person.queue = ["Twin", 2]                                  # update
    act(win, "scan")
    saved_to(win)
    assert [len(cat.db.children(d, None)) for d in (older, newer)] == [1, 2]
    assert win.back_stack == [] and win.fwd_stack == []
    person.queue = ["Twin", 0]
    act(win, "scan")
    assert "Thumbnails are turned off" in person.asked_details[-1]
    win.prefs.thumbnails = True
    person.queue = ["Twin", 0]
    act(win, "scan")
    assert "Thumbnails are turned off" not in person.asked_details[-1]


if __name__ == "__main__":
    ui.run(globals())
