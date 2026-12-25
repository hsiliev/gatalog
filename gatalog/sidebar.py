"""The tree of open catalogs: catalog > group > disc > folders. Folders are read when a row is opened."""
from __future__ import annotations

from gi.repository import Gio, GObject, Gtk, Pango

from . import model
from .widgets import box, on_right_click

ICONS = {"catalog": "folder-documents", "group": "folder", "disc": "media-optical", "dir": "folder"}


class TreeItem(GObject.Object):
    label = GObject.Property(type=str)

    def __init__(self, node: model.Node, expandable: bool = True):
        super().__init__(label=node.cat.label if node.kind == "catalog" else node.name)
        self.node, self.expandable = node, expandable


def _below(node: model.Node) -> list[TreeItem]:
    if node.kind in ("catalog", "group"):
        return [TreeItem(n) for n in model.children_of(node)]
    return [TreeItem(model.entry_node(node.cat, e, node.group), has_sub)
            for e, has_sub in node.cat.db.tree_children(node.disc_id, node.entry_id)]


class LazyList(GObject.Object, Gio.ListModel):
    """The rows below a node, queried the first time they are counted."""

    def __init__(self, node: model.Node):
        super().__init__()
        self.node, self.items = node, None

    def _load(self) -> list[TreeItem]:
        if self.items is None:
            self.items = _below(self.node)
        return self.items

    def do_get_item_type(self):
        return TreeItem.__gtype__

    def do_get_n_items(self):
        return len(self._load())

    def do_get_item(self, position):
        items = self._load()
        return items[position] if position < len(items) else None


def _catalog_item(cat: model.Cat) -> TreeItem:
    return TreeItem(model.catalog_node(cat), bool(cat.db.discs()))


class Sidebar:
    def __init__(self, on_select, on_menu):
        self.on_select, self.on_menu = on_select, on_menu
        self.silent = False             # set while the program itself moves the selection
        self.roots = Gio.ListStore(item_type=TreeItem)
        self.tree = Gtk.TreeListModel.new(self.roots, False, False,
                                          lambda item: LazyList(item.node) if item.expandable else None)
        self.selection = Gtk.SingleSelection(autoselect=False, can_unselect=True, model=self.tree)
        self.selection.connect("notify::selected-item", self._selected)
        factory = Gtk.SignalListItemFactory()
        for signal, handler in (("setup", self._setup), ("bind", self._bind), ("unbind", self._unbind)):
            factory.connect(signal, handler)
        self.view = Gtk.ListView(model=self.selection, factory=factory, css_classes=["navigation-sidebar"])
        self.view.connect("activate", self._activated)
        self.widget = Gtk.ScrolledWindow(child=self.view, vexpand=True)

    # ------------------------------------------------------------------ rows
    def _setup(self, _factory, cell):
        cell_box = box(Gtk.Image(), Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END), spacing=6)
        expander = Gtk.TreeExpander(child=cell_box)
        on_right_click(expander, lambda widget, x, y: self._menu(cell, widget, x, y))
        cell.set_child(expander)

    def _bind(self, _factory, cell):
        row = cell.get_item()
        item = row.get_item()
        expander = cell.get_child()
        expander.set_list_row(row)
        image = expander.get_child().get_first_child()
        image.set_from_icon_name(ICONS[item.node.kind])
        cell.binding = item.bind_property("label", image.get_next_sibling(), "label", GObject.BindingFlags.SYNC_CREATE)

    def _unbind(self, _factory, cell):
        cell.binding.unbind()

    def _menu(self, cell, widget, x, y):
        self.selection.set_selected(cell.get_position())
        self.on_menu([cell.get_item().get_item().node], widget, x, y)

    def _selected(self, *_):
        row = self.selection.get_selected_item()
        if row is not None and not self.silent:
            self.on_select(row.get_item().node)

    def _activated(self, _view, position):
        row = self.tree.get_row(position)
        row.set_expanded(not row.get_expanded())

    # ------------------------------------------------------------------ catalogs
    def _root_position(self, cat: model.Cat) -> int | None:
        return next((i for i, item in enumerate(self.roots) if item.node.cat is cat), None)

    def add(self, cat: model.Cat) -> None:
        self.roots.append(_catalog_item(cat))

    def remove(self, cat: model.Cat) -> None:
        if (i := self._root_position(cat)) is not None:
            self.roots.remove(i)

    def relabel(self, cat: model.Cat) -> None:
        if (i := self._root_position(cat)) is not None:
            self.roots.get_item(i).label = cat.label

    def refresh(self, cat: model.Cat) -> None:
        """Read the catalog again (its discs changed) and leave it open."""
        if (i := self._root_position(cat)) is None:
            return
        self.roots.splice(i, 1, [_catalog_item(cat)])
        if (position := self._find(model.catalog_node(cat))) is not None:
            self.tree.get_row(position).set_expanded(True)

    # ------------------------------------------------------------------ positions
    def _find(self, node: model.Node) -> int | None:
        key = model.node_key(node)
        for i in range(self.tree.get_n_items()):
            if model.node_key(self.tree.get_row(i).get_item().node) == key:
                return i
        return None

    def reveal(self, node: model.Node) -> None:
        """Open the tree down to `node` (a file: to its folder) and select it, without calling back."""
        position = None
        for step in (s for s in model.chain_of(node) if s.kind != "file"):
            if position is not None:
                self.tree.get_row(position).set_expanded(True)
            position = self._find(step)
            if position is None:
                return
        self.silent = True
        try:
            self.selection.set_selected(position)
            self.view.scroll_to(position, Gtk.ListScrollFlags.NONE, None)
        finally:
            self.silent = False

    def labels(self) -> list[str]:
        return [self.tree.get_row(i).get_item().label for i in range(self.tree.get_n_items())]

    def select_position(self, position: int) -> None:
        self.selection.set_selected(position)
