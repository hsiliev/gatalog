"""What is in the selected folder, as icons or as a list. Both views share one model, order and selection."""
from __future__ import annotations

from gi.repository import Gio, GLib, GObject, Gtk, Pango

from . import model
from .db import sort_key
from .widgets import box, on_right_click, texture, type_icon

LIST_PX = 22            # list view icon size
NAME, SIZE, TYPE, MODIFIED, DETAILS = "Name", "Size", "Type", "Modified", "Details"
SORT_KEYS = {NAME: "name", SIZE: "bytes", TYPE: "type", MODIFIED: "modified", DETAILS: "details"}


class Item(GObject.Object):
    def __init__(self, node: model.Node, px: int):
        super().__init__()
        self.node, self.row, self.px = node, model.row_of(node), px


def _compare(a: Item, b: Item, key: str) -> int:
    x, y = getattr(a.row, key), getattr(b.row, key)
    if isinstance(x, str):
        x, y = sort_key(x), sort_key(y)
    return (x > y) - (x < y)


def _thumbnail(node: model.Node):
    if node.entry is None or not node.entry.has_thumb:
        return None
    data = node.cat.db.thumbnail(node.disc_id, node.entry_id)
    return texture(data, node.entry.info) if data else None


def show_picture(image: Gtk.Image, item: Item) -> None:
    """The thumbnail if the catalog has one, otherwise the icon of the kind of thing."""
    image.set_pixel_size(item.px)
    if (picture := _thumbnail(item.node)) is not None:
        image.set_from_paintable(picture)
    elif item.row.icon:
        image.set_from_icon_name(item.row.icon)
    else:
        image.set_from_gicon(type_icon(item.row.name))


class Content:
    def __init__(self, on_activate, on_selection, on_menu):
        self.on_activate, self.on_menu = on_activate, on_menu
        self.store = Gio.ListStore(item_type=Item)
        self.columnview = Gtk.ColumnView(enable_rubberband=True)
        self.sorted = Gtk.SortListModel(model=self.store, sorter=self.columnview.get_sorter())
        self.selection = Gtk.MultiSelection(model=self.sorted)
        self.selection.connect("selection-changed", lambda *_: on_selection())
        self.columns = self._add_columns()
        self.columnview.set_model(self.selection)
        self.gridview = Gtk.GridView(model=self.selection, factory=self._factory(self._setup_icon, self._bind_icon),
                                     enable_rubberband=True, max_columns=64)
        self.widget = Gtk.Stack(vexpand=True, hexpand=True)
        for name, view in (("icons", self.gridview), ("list", self.columnview)):
            view.connect("activate", lambda _v, position: self.activate(position))
            self.widget.add_named(Gtk.ScrolledWindow(child=view), name)

    # ------------------------------------------------------------------ cells
    def _factory(self, setup, bind) -> Gtk.SignalListItemFactory:
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _f, cell: setup(cell))
        factory.connect("bind", lambda _f, cell: bind(cell, cell.get_item()))
        return factory

    def _cell(self, cell, child: Gtk.Widget) -> None:
        on_right_click(child, lambda widget, x, y: self._menu(cell.get_position(), widget, x, y))
        cell.set_child(child)

    def _setup_icon(self, cell):
        label = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, justify=Gtk.Justification.CENTER, lines=3,
                          ellipsize=Pango.EllipsizeMode.END, max_width_chars=1, hexpand=True)
        self._cell(cell, box(Gtk.Image(), label, vertical=True, spacing=4))

    def _bind_icon(self, cell, item):
        image = cell.get_child().get_first_child()
        cell.get_child().set_size_request(item.px + 54, -1)
        show_picture(image, item)
        image.get_next_sibling().set_label(item.row.name)

    def _setup_name(self, cell):
        label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self._cell(cell, box(Gtk.Image(), label, spacing=6))

    def _bind_name(self, cell, item):
        image = cell.get_child().get_first_child()
        show_picture(image, item)
        image.set_pixel_size(LIST_PX)
        image.get_next_sibling().set_label(item.row.name)

    def _setup_text(self, cell):
        self._cell(cell, Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))

    def _add_columns(self) -> dict:
        columns = {}
        for title, key in SORT_KEYS.items():
            if title == NAME:
                factory = self._factory(self._setup_name, self._bind_name)
            else:
                factory = self._factory(self._setup_text,
                                        lambda cell, item, key=("size" if title == SIZE else key):
                                        cell.get_child().set_label(getattr(item.row, key)))
            sorter = Gtk.CustomSorter.new(lambda a, b, _d, key=key: _compare(a, b, key), None)
            column = Gtk.ColumnViewColumn(title=title, factory=factory, sorter=sorter, resizable=True,
                                          expand=title == NAME)
            self.columnview.append_column(column)
            columns[title] = column
        return columns

    def _menu(self, position, widget, x, y):
        if not self.selection.is_selected(position):
            self.selection.select_item(position, True)
        self.on_menu(self.selected(), widget, x, y)

    # ------------------------------------------------------------------ rows
    def show(self, nodes: list[model.Node], px: int) -> None:
        self.store.splice(0, self.store.get_n_items(), [Item(n, px) for n in nodes])

    def set_list(self, list_view: bool) -> None:
        self.widget.set_visible_child_name("list" if list_view else "icons")

    def focus(self) -> None:
        self.widget.get_visible_child().grab_focus()

    def __len__(self) -> int:
        return self.store.get_n_items()

    def nodes(self) -> list[model.Node]:
        """The nodes as they were given, whatever the order on screen."""
        return [item.node for item in self.store]

    def node_at(self, position: int) -> model.Node:
        return self.sorted.get_item(position).node

    def names(self) -> list[str]:
        return [item.row.name for item in self.sorted]

    def selected(self) -> list[model.Node]:
        return [self.node_at(i) for i in range(len(self)) if self.selection.is_selected(i)]

    def select(self, positions: list[int]) -> None:
        self.selection.unselect_all()
        for position in positions:
            self.selection.select_item(position, False)

    def activate(self, position: int) -> None:
        self.on_activate(self.node_at(position))
