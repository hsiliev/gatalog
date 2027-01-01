"""Small GTK widgets and helpers: CSS and icons, buttons, pictures of nodes, context menus."""
from __future__ import annotations

import os

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Graphene, Gtk  # noqa: E402

from .model import thumbnail_turn  # noqa: E402

CSS = """
button.scan-button label { font-weight: bold; }
button.start-action { padding: 10px 16px; }
.recent-list { border: 1px solid alpha(currentColor, 0.12); border-radius: 8px; }
box.pathbar button { padding: 3px 8px; }
"""

ICON_DIR = os.path.join(os.path.dirname(__file__), "icons")
APP_ICON = "org.gatalog.Gatalog"


def setup_display() -> None:
    """The app's style and icons, once per display."""
    display = Gdk.Display.get_default()
    css = Gtk.CssProvider()
    css.load_from_data(CSS, -1)
    Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    Gtk.IconTheme.get_for_display(display).add_search_path(ICON_DIR)   # our own icons
    Gtk.Window.set_default_icon_name(APP_ICON)


def set_margins(widget: Gtk.Widget, size: int) -> None:
    for side in (widget.set_margin_top, widget.set_margin_bottom, widget.set_margin_start, widget.set_margin_end):
        side(size)


def box(*children, vertical: bool = False, spacing: int = 0, classes=(), **props) -> Gtk.Box:
    orientation = Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL
    result = Gtk.Box(orientation=orientation, spacing=spacing, **props)
    for name in classes:
        result.add_css_class(name)
    for child in children:
        result.append(child)
    return result


def labeled_button(icon: str | None, text: str, spinner: bool = False, **props) -> Gtk.Button:
    """Button with an icon (or a spinner) and text and a clear gap between them."""
    btn = Gtk.Button(**props)
    if spinner:
        picture = btn.spinner = Gtk.Spinner()
    else:
        picture = Gtk.Image(icon_name=icon)
    btn.set_child(box(picture, Gtk.Label(label=text), spacing=8))
    return btn


def icon_button(icon: str, tip: str, action: str | None = None) -> Gtk.Button:
    btn = Gtk.Button(icon_name=icon, tooltip_text=tip)
    if action:
        btn.set_action_name(action)
    return btn


def clear_box(container: Gtk.Box) -> None:
    while (child := container.get_first_child()) is not None:
        container.remove(child)


_ROTATIONS = {90: GdkPixbuf.PixbufRotation.CLOCKWISE, 180: GdkPixbuf.PixbufRotation.UPSIDEDOWN,
              270: GdkPixbuf.PixbufRotation.COUNTERCLOCKWISE}


def texture(data: bytes, note: str = "") -> Gdk.Texture | None:
    """The picture in `data`, turned upright if the image's note says it is not."""
    try:
        picture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
        # only WhereIsIt's thumbnails (JPEG) can be sideways: a scan (WebP) has already turned its own
        turn = thumbnail_turn(note, picture.get_width(), picture.get_height()) if data.startswith(b"\xff\xd8") else 0
        if not turn:
            return picture
        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        return Gdk.Texture.new_for_pixbuf(loader.get_pixbuf().rotate_simple(_ROTATIONS[turn]))
    except GLib.Error:
        return None


def type_icon(name: str) -> Gio.Icon:
    return Gio.content_type_get_icon(Gio.content_type_guess(name, None)[0])


def on_right_click(widget: Gtk.Widget, handler) -> None:
    """Call handler(widget, x, y) on a secondary click."""
    click = Gtk.GestureClick(button=3)

    def pressed(_gesture, _n, x, y):
        _gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        handler(widget, x, y)
    click.connect("pressed", pressed)
    widget.add_controller(click)


def popup_menu(parent: Gtk.Widget, source: Gtk.Widget, x: float, y: float, entries: list) -> None:
    """A context menu of (text, function) pairs at the point (x, y) of `source`."""
    model, group = Gio.Menu(), Gio.SimpleActionGroup()
    for i, (text, fn) in enumerate(entries):
        action = Gio.SimpleAction.new(str(i), None)
        action.connect("activate", lambda _a, _p, fn=fn: fn())
        group.add_action(action)
        model.append(text, f"ctx.{i}")
    pop = Gtk.PopoverMenu.new_from_model(model)
    pop.set_has_arrow(False)
    pop.set_halign(Gtk.Align.START)
    pop.insert_action_group("ctx", group)
    _ok, point = source.compute_point(parent, Graphene.Point().init(x, y))
    spot = Gdk.Rectangle()
    spot.x, spot.y, spot.width, spot.height = int(point.x), int(point.y), 1, 1
    pop.set_parent(parent)
    pop.set_pointing_to(spot)
    # the chosen action runs after "closed", so drop the popover once the loop is idle
    pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
    pop.popup()
