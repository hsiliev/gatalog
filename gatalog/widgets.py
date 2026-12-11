"""Small GTK3 widgets and helpers: start-screen glyph, icon lookup, thumbnails, number formatting."""
from __future__ import annotations

import datetime
import math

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


class StartIcon(Gtk.DrawingArea):
    """Big start-screen glyph: a grey rounded square holding a white frame and a disc."""
    SIZE = 112

    def __init__(self):
        super().__init__()
        self.set_size_request(self.SIZE, self.SIZE)
        self.set_halign(Gtk.Align.CENTER)
        self.connect("draw", self.on_draw)

    def on_draw(self, _w, cr):
        a = self.get_allocation()
        u = min(a.width, a.height) / 112.0
        cr.translate((a.width - 112 * u) / 2, (a.height - 112 * u) / 2)
        cr.scale(u, u)

        def rounded(x, y, w, h, r):
            cr.new_sub_path()
            for cx, cy, a0 in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90), (x + r, y + r, 180)):
                cr.arc(cx, cy, r, math.radians(a0), math.radians(a0 + 90))
            cr.close_path()

        rounded(0, 0, 112, 112, 26)
        cr.set_source_rgb(0.54, 0.54, 0.54)
        cr.fill()
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(9)
        cr.new_path()
        cr.move_to(20, 52); cr.line_to(20, 28); cr.curve_to(20, 23, 23, 20, 28, 20); cr.line_to(84, 20)
        cr.curve_to(89, 20, 92, 23, 92, 28); cr.line_to(92, 52)
        cr.move_to(20, 60); cr.line_to(20, 84); cr.curve_to(20, 89, 23, 92, 28, 92); cr.line_to(84, 92)
        cr.curve_to(89, 92, 92, 89, 92, 84); cr.line_to(92, 60)
        cr.stroke()
        cr.set_line_width(5)
        cr.arc(56, 56, 22, 0, 2 * math.pi)
        cr.stroke()
        cr.arc(56, 56, 6, 0, 2 * math.pi)
        cr.fill()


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
