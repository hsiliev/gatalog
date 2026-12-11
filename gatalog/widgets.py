"""Small GTK3 widgets and helpers: start-screen glyph, icon lookup, thumbnails, number formatting."""
from __future__ import annotations

import datetime
import math
import os

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

START_CSS = b"""
combobox.start-selector button, button.start-refresh {
    background: #e6e6e6; background-image: none; border: none; box-shadow: none;
    border-radius: 6px; padding: 7px 14px; font-weight: bold;
}
combobox.start-selector button:hover, button.start-refresh:hover { background: #dadada; }
combobox.start-selector button:disabled, button.start-refresh:disabled { background: #eeeeee; }
button.start-refresh { padding: 7px 10px; }
button.scan-button label { font-weight: bold; }
button.start-action { padding: 10px 16px; }
.recent-list { background: #fff; border: 1px solid #e2e2e2; border-radius: 8px; }
box.pathbar button { padding: 3px 8px; }
.dim { opacity: 0.65; }
"""


def install_css() -> None:
    css = Gtk.CssProvider()
    css.load_from_data(START_CSS)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


ICON_DIR = os.path.join(os.path.dirname(__file__), "icons")
ICON_FILE = os.path.join(ICON_DIR, "org.gatalog.Gatalog.svg")


def StartIcon(size: int = 160) -> Gtk.Image:
    """Big start-screen glyph: the app icon."""
    img = Gtk.Image.new_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_size(ICON_FILE, size, size))
    img.set_halign(Gtk.Align.CENTER)
    return img


def labeled_button(icon: str | None, text: str, spinner: bool = False, **props) -> Gtk.Button:
    """Button with an icon (or a spinner) and text and a clear gap between them."""
    btn = Gtk.Button(**props)
    box = Gtk.Box(spacing=8)
    if spinner:
        btn.spinner = Gtk.Spinner()
        box.pack_start(btn.spinner, False, False, 0)
    else:
        box.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON), False, False, 0)
    label = Gtk.Label(label=text)
    box.pack_start(label, False, False, 0)
    btn.add(box)
    box.show_all()
    btn.text_label = label
    return btn


# ------------------------------------------------------------------ formatting
def human_size(n: int | None) -> str:
    return GLib.format_size(n or 0)


def format_time(ts: int | None, date_only: bool = False) -> str:
    """Catalog times are local wall-clock seconds (no zone), so format without converting."""
    if not ts:
        return ""
    dt = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=ts)
    return dt.strftime("%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ icons and thumbnails
_icon_cache: dict[tuple, GdkPixbuf.Pixbuf] = {}


def themed_icon(name: str, size: int) -> GdkPixbuf.Pixbuf | None:
    key = (name, size)
    if key not in _icon_cache:
        theme = Gtk.IconTheme.get_default()
        try:
            _icon_cache[key] = theme.load_icon(name, size, 0)
        except GLib.Error:
            try:
                _icon_cache[key] = theme.load_icon("text-x-generic", size, 0)
            except GLib.Error:
                return None
    return _icon_cache[key]


def file_icon(name: str, size: int) -> GdkPixbuf.Pixbuf | None:
    ctype, _uncertain = Gio.content_type_guess(name, None)
    key = ("ct", ctype, size)
    if key not in _icon_cache:
        theme = Gtk.IconTheme.get_default()
        info = theme.lookup_by_gicon(Gio.content_type_get_icon(ctype), size, Gtk.IconLookupFlags.FORCE_SIZE)
        try:
            _icon_cache[key] = info.load_icon() if info else themed_icon("text-x-generic", size)
        except GLib.Error:
            _icon_cache[key] = themed_icon("text-x-generic", size)
    return _icon_cache[key]


def pixbuf_from_bytes(data: bytes, max_side: int) -> GdkPixbuf.Pixbuf | None:
    try:
        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        pb = loader.get_pixbuf()
    except GLib.Error:
        return None
    if pb is None:
        return None
    w, h = pb.get_width(), pb.get_height()
    if max(w, h) > max_side:
        k = max_side / max(w, h)
        pb = pb.scale_simple(max(1, int(w * k)), max(1, int(h * k)), GdkPixbuf.InterpType.BILINEAR)
    return pb
