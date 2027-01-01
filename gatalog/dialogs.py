"""Every dialog. None of them blocks: each takes a function to call with the answer."""
from __future__ import annotations

from gi.repository import Gio, GLib, Gtk

from .model import Properties
from .prefs import Prefs
from .widgets import box, set_margins, texture

CODEPAGES = (("cp1251", "Cyrillic (Windows-1251)"), ("cp1252", "Western (Windows-1252)"),
             ("cp1250", "Central European (Windows-1250)"), ("cp1253", "Greek (Windows-1253)"),
             ("cp1254", "Turkish (Windows-1254)"), ("utf-8", "UTF-8"))


# ------------------------------------------------------------------ the system's dialogs
def _answer(finish, result, convert, then) -> None:
    try:
        value = finish(result)
    except GLib.Error:                  # dismissed
        return
    then(convert(value))


def _path(file: Gio.File) -> str:
    return file.get_path()


def _paths(files) -> list[str]:
    return [f.get_path() for f in files]


def alert(parent, message: str, detail: str, buttons: list, cancel: int, then) -> None:
    """Ask a question; `then` gets the index of the button (`cancel` when the dialog is dismissed)."""
    dlg = Gtk.AlertDialog(message=message, detail=detail, buttons=buttons, cancel_button=cancel)
    dlg.choose(parent, None, lambda d, res: _answer(d.choose_finish, res, int, then))


def error(parent, message) -> None:
    Gtk.AlertDialog(message=str(message), buttons=["Close"]).show(parent)


def open_files(parent, title: str, filter_name: str, patterns, then) -> None:
    flt = Gtk.FileFilter(name=filter_name)
    for pattern in patterns:
        flt.add_pattern(pattern)
    filters = Gio.ListStore(item_type=Gtk.FileFilter)
    filters.append(flt)
    dlg = Gtk.FileDialog(title=title, filters=filters)
    dlg.open_multiple(parent, None, lambda d, res: _answer(d.open_multiple_finish, res, _paths, then))


def save_file(parent, title: str, folder: str, name: str, then) -> None:
    dlg = Gtk.FileDialog(title=title, initial_folder=Gio.File.new_for_path(folder), initial_name=name)
    dlg.save(parent, None, lambda d, res: _answer(d.save_finish, res, _path, then))


def select_folder(parent, title: str, then) -> None:
    dlg = Gtk.FileDialog(title=title)
    dlg.select_folder(parent, None, lambda d, res: _answer(d.select_folder_finish, res, _path, then))


# ------------------------------------------------------------------ this app's dialogs
def _window(parent, title: str, *buttons) -> tuple[Gtk.Window, Gtk.Box]:
    """A modal window with a body to fill and a row of (text, function) buttons; Escape closes it."""
    win = Gtk.Window(title=title, transient_for=parent, modal=True, destroy_with_parent=True)
    keys = Gtk.ShortcutController()
    keys.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("Escape"),
                                       Gtk.NamedAction.new("window.close")))
    win.add_controller(keys)
    body = box(vertical=True, spacing=10)
    row = box(spacing=8, halign=Gtk.Align.END)
    for text, fn in buttons:
        button = Gtk.Button(label=text)
        button.connect("clicked", lambda _b, fn=fn: fn())
        row.append(button)
    frame = box(body, row, vertical=True, spacing=14)
    set_margins(frame, 14)
    win.set_child(frame)
    return win, body


def ask_text(parent, title: str, prompt: str, default: str, accept: str, then) -> None:
    """Ask for one line of text; `then` gets it stripped, and only if something is left."""
    entry = Gtk.Entry(text=default, width_chars=40)

    def done():
        text = entry.get_text().strip()
        win.destroy()
        if text:
            then(text)
    win, body = _window(parent, title, ("Cancel", lambda: win.destroy()), (accept, done))
    entry.connect("activate", lambda _e: done())
    body.append(Gtk.Label(label=prompt, xalign=0))
    body.append(entry)
    win.present()


def _value_grid(rows: list) -> Gtk.Grid:
    grid = Gtk.Grid(row_spacing=6, column_spacing=14)
    for i, (name, value) in enumerate(rows):
        label = Gtk.Label(label=name, xalign=1, yalign=0, css_classes=["dim-label"])
        grid.attach(label, 0, i, 1, 1)
        grid.attach(Gtk.Label(label=value, xalign=0, selectable=True, wrap=True, max_width_chars=48), 1, i, 1, 1)
    return grid


def _note(text: str) -> Gtk.ScrolledWindow:
    view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR, cursor_visible=False)
    view.get_buffer().set_text(text)
    return Gtk.ScrolledWindow(child=view, min_content_height=90, max_content_height=240, vexpand=True,
                              propagate_natural_height=True, has_frame=True)


def _thumbnail(data: bytes | None, note: str) -> Gtk.Image | None:
    picture = texture(data, note) if data else None
    if picture is None:
        return None
    side = min(256, max(picture.get_width(), picture.get_height()))
    return Gtk.Image(paintable=picture, pixel_size=side)


def properties(parent, props: Properties) -> None:
    win, body = _window(parent, "Properties", ("Close", lambda: win.destroy()))
    win.set_default_size(460, -1)
    parts = (_thumbnail(props.thumb, props.info), _value_grid(props.rows), _note(props.info) if props.info else None)
    for part in parts:
        if part is not None:
            body.append(part)
    win.present()


def preferences(parent, prefs: Prefs) -> None:
    keys = [key for key, _text in CODEPAGES]
    thumbs = Gtk.CheckButton(label="Make a thumbnail of every image when scanning", active=prefs.thumbnails)
    size = Gtk.SpinButton.new_with_range(48, 512, 16)
    size.set_value(prefs.thumb_size)
    encoding = Gtk.DropDown.new_from_strings([text for _key, text in CODEPAGES])
    encoding.set_selected(keys.index(prefs.codepage) if prefs.codepage in keys else 0)

    def changed(*_):
        prefs.thumbnails = thumbs.get_active()
        prefs.thumb_size = int(size.get_value())
        prefs.codepage = keys[encoding.get_selected()]
        prefs.save()
    for widget, signal in ((thumbs, "toggled"), (size, "value-changed"), (encoding, "notify::selected")):
        widget.connect(signal, changed)
    win, body = _window(parent, "Preferences", ("Close", lambda: win.destroy()))
    grid = Gtk.Grid(row_spacing=10, column_spacing=12)
    grid.attach(thumbs, 0, 0, 2, 1)
    grid.attach(Gtk.Label(label="Thumbnail size (px)", xalign=1), 0, 1, 1, 1)
    grid.attach(size, 1, 1, 1, 1)
    grid.attach(Gtk.Label(label="Text encoding of imported catalogs", xalign=1), 0, 2, 1, 1)
    grid.attach(encoding, 1, 2, 1, 1)
    body.append(grid)
    win.present()
