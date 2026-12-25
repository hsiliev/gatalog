"""The dialogs this app builds itself. Needs a display, like test_app.py."""
import os
import tempfile

import ui_harness as ui
from gatalog.model import Properties
from gatalog.prefs import Prefs
from gi.repository import Gdk, Gio, Gtk
from sample_catalog import PNG


def dialog(title):
    return next(w for w in Gtk.Window.list_toplevels() if w.get_title() == title and w.get_visible())


def press(window, text):
    next(b for b in ui.widgets(window, Gtk.Button) if b.get_label() == text).emit("clicked")
    ui.pump()


def entry(window):
    return next(ui.widgets(window, Gtk.Entry))


def test_ask_text_returns_the_stripped_text_or_nothing():
    got = []
    ui.REAL["ask_text"](None, "Name", "Your name:", "old", "Keep", got.append)
    entry(dialog("Name")).set_text("  new  ")
    press(dialog("Name"), "Keep")
    ui.REAL["ask_text"](None, "Name", "Your name:", "old", "Keep", got.append)
    press(dialog("Name"), "Cancel")
    ui.REAL["ask_text"](None, "Name", "Your name:", "  ", "Keep", got.append)
    entry(dialog("Name")).emit("activate")
    assert got == ["new"]


def test_properties_show_values_note_and_thumbnail():
    ui.REAL["properties"](None, Properties([("Name", "a.jpg")], info="a note", thumb=PNG))
    box = dialog("Properties")
    ui.pump()
    assert {"Name", "a.jpg"} <= set(ui.labels(box))
    buffer = next(ui.widgets(box, Gtk.TextView)).get_buffer()
    assert buffer.get_text(*buffer.get_bounds(), False) == "a note"
    assert any(isinstance(i.get_paintable(), Gdk.Texture) for i in ui.widgets(box, Gtk.Image))
    press(box, "Close")
    assert not box.get_visible()
    ui.REAL["properties"](None, Properties([("Name", "plain")], thumb=b"broken"))
    plain = dialog("Properties")
    assert not list(ui.widgets(plain, Gtk.TextView)) and not any(isinstance(i.get_paintable(), Gdk.Texture) for i in ui.widgets(plain, Gtk.Image))


def test_preferences_are_saved_as_they_change():
    prefs = Prefs()
    ui.REAL["preferences"](None, prefs)
    box = dialog("Preferences")
    next(ui.widgets(box, Gtk.CheckButton)).set_active(False)
    next(ui.widgets(box, Gtk.SpinButton)).set_value(320)
    next(ui.widgets(box, Gtk.DropDown)).set_selected(1)
    assert (prefs.thumbnails, prefs.thumb_size, prefs.codepage) == (False, 320, "cp1252")
    assert Prefs.load().thumb_size == 320
    press(box, "Close")


def test_preferences_show_what_is_set():
    ui.REAL["preferences"](None, Prefs(thumbnails=False, thumb_size=96, codepage="cp1253"))
    box = dialog("Preferences")
    assert next(ui.widgets(box, Gtk.DropDown)).get_selected() == 3
    assert not next(ui.widgets(box, Gtk.CheckButton)).get_active()
    assert next(ui.widgets(box, Gtk.SpinButton)).get_value() == 96
    press(box, "Close")
    ui.REAL["preferences"](None, Prefs(codepage="unknown"))
    assert next(ui.widgets(dialog("Preferences"), Gtk.DropDown)).get_selected() == 0


def test_answers_of_the_system_dialogs():
    """The GTK file and alert dialogs cannot be clicked from here: check what their answers turn into."""
    got = []

    class Done:
        def __init__(self, value):
            self.value = value

        def finish(self, _result):
            if self.value is None:
                raise ui.GLib.Error("dismissed")
            return self.value

    one = Gio.File.new_for_path("/a/b")
    from gatalog import dialogs
    dialogs._answer(Done(one).finish, None, dialogs._path, got.append)
    dialogs._answer(Done([one, one]).finish, None, dialogs._paths, got.append)
    dialogs._answer(Done(None).finish, None, dialogs._path, got.append)
    assert got == ["/a/b", ["/a/b", "/a/b"]]


def test_system_dialogs_open():
    folder = tempfile.mkdtemp()
    ui.REAL["open_files"](None, "Open", "All", ("*",), print)
    ui.REAL["save_file"](None, "Save", folder, "x.gatalog", print)
    ui.REAL["select_folder"](None, "Folder", print)
    ui.REAL["alert"](None, "Question?", "Detail", ["No", "Yes"], 0, print)
    ui.REAL["error"](None, "Broken")
    ui.pump()
    assert os.path.isdir(folder)


if __name__ == "__main__":
    ui.run(globals())
