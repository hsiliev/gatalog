"""GTK3 front end. Start screen and header like gInlay (Scan, drive selector, preferences in the menu); once a catalog is
open the window turns into a file browser: open catalogs and their discs/folders in a tree on the left, the
content of the selected folder on the right (icon or list view, thumbnails where the catalog has them)."""
from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk  # noqa: E402

from . import drives  # noqa: E402
from .db import CatalogDB, Disc, Entry, delete_catalog_files, new_unsaved_path, write_copy  # noqa: E402
from .importer import Cancelled, import_ctf, scan_folder  # noqa: E402
from .jobs import Cancelled as JobCancelled  # noqa: E402
from .prefs import Prefs  # noqa: E402
from .widgets import (ICON_DIR, ICON_FILE, StartIcon, file_icon, format_time, human_size, install_css, labeled_button,  # noqa: E402
                      pixbuf_from_bytes, themed_icon)

ICON_PX = 64            # default icon view item size (zoom slider: ZOOM_MIN..ZOOM_MAX)
ZOOM_MIN, ZOOM_MAX = 32, 192
LIST_PX = 22            # list view icon size
CHOOSE = "choose"
FOLDER = "folder"
CODEPAGES = (("cp1251", "Cyrillic (Windows-1251)"), ("cp1252", "Western (Windows-1252)"),
             ("cp1250", "Central European (Windows-1250)"), ("cp1253", "Greek (Windows-1253)"),
             ("cp1254", "Turkish (Windows-1254)"), ("utf-8", "UTF-8"))


class Cat:
    """An open catalog file."""

    def __init__(self, path: str, db: CatalogDB, saved: bool = True):
        self.path, self.db = path, db
        self.saved = saved            # False: lives in a temporary file until the user saves it
        self.source_dir: str | None = None    # folder of the .ctf an imported catalog came from (Save starts there)

    @property
    def name(self) -> str:
        return self.db.name

    @property
    def label(self) -> str:
        return self.name if self.saved else f"{self.name} (unsaved)"


@dataclass
class Node:
    kind: str                       # catalog | group | disc | dir | file
    cat: Cat
    disc_id: int | None = None
    entry_id: int | None = None
    group: str | None = None
    name: str = ""
    entry: Entry | None = None
    disc: Disc | None = None
    note: str = ""                  # extra detail for search results


def node_key(n: Node | None):
    return None if n is None else (n.kind, n.cat.path, n.disc_id, n.entry_id, n.group)


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Gatalog")
        self.set_default_size(1180, 760)
        install_css()
        self.prefs = Prefs.load()
        self.cats: list[Cat] = []
        self.node: Node | None = None
        self.back_stack: list[Node] = []
        self.fwd_stack: list[Node] = []
        self.busy = False
        self.job_token = 0
        self.cancel: threading.Event | None = None
        self.folder: str | None = None
        self.actions: dict[str, Gio.SimpleAction] = {}
        self.sources = Gtk.ListStore(str, str)
        self.source_combos: list[Gtk.ComboBox] = []
        self._source_id = None
        self._silent = False
        self.thumb_token = 0

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._build_ready_page(), "ready")
        self.stack.add_named(self._build_browser_page(), "browser")
        self.add(self.stack)
        self.set_titlebar(self._build_header())
        self._add_actions()
        self.reload_drives()
        self.connect("notify::is-active", self.on_active_changed)
        self.connect("delete-event", self.on_close)
        self.show_all()
        self.stack.set_visible_child_name("ready")
        self.progress.hide()
        self.stop_btn.hide()
        for b in (self.scan_btn, self.new_btn, self.open_btn, self.import_btn):
            b.set_no_show_all(True)
        self.update_ui()
        for path in list(self.prefs.open_catalogs):
            if os.path.exists(path):
                self.open_catalog(path, quiet=True)
            else:
                self.prefs.open_catalogs.remove(path)

    # ------------------------------------------------------------------ actions, header
    def _add_actions(self):
        app = self.get_application()
        table = (
            ("scan", self.on_scan, "<Primary>r"), ("stop", self.on_stop, None),
            ("new", self.on_new_catalog, "<Primary>n"), ("open", self.on_open, "<Primary>o"),
            ("import", self.on_import, "<Primary>i"), ("save", self.on_save, "<Primary>s"), ("save-as", self.on_save_copy, "<Primary><Shift>s"), ("preferences", self.on_preferences, "<Primary>comma"), ("close-catalog", self.on_close_catalog, "<Primary>w"),
            ("back", self.go_back, "<Alt>Left"), ("forward", self.go_forward, "<Alt>Right"),
            ("up", self.go_up, "<Alt>Up"), ("find", self.on_find, "<Primary>f"),
            ("properties", self.on_properties, "<Alt>Return"),
            ("refresh-drives", lambda *_: self.reload_drives(), "F5"), ("quit", lambda *_: self.close(), "<Primary>q"),
        )
        for name, fn, accel in table:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda _a, _p, fn=fn: fn())
            self.add_action(act)
            self.actions[name] = act
            if accel:
                app.set_accels_for_action(f"win.{name}", [accel])

    def _build_header(self):
        hb = Gtk.HeaderBar(show_close_button=True, title="Gatalog")
        self.scan_btn = labeled_button("drive-optical-symbolic", "Scan", action_name="win.scan",
                                       tooltip_text="Scan the selected drive or folder into a catalog (Ctrl+R)")
        self.scan_btn.get_style_context().add_class("scan-button")
        self.new_btn = labeled_button("document-new-symbolic", "New catalog", action_name="win.new",
                                      tooltip_text="Create an empty catalog (Ctrl+N)")
        self.open_btn = labeled_button("document-open-symbolic", "Open catalog", action_name="win.open",
                                       tooltip_text="Open a catalog file (Ctrl+O)")
        self.import_btn = labeled_button("gatalog-import-symbolic", "Import WhereIsIt catalog", action_name="win.import",
                                         tooltip_text="Convert WhereIsIt .ctf catalogs (Ctrl+I)")
        self.stop_btn = labeled_button(None, "Stop", spinner=True, action_name="win.stop", tooltip_text="Stop")
        self.stop_btn.get_style_context().add_class("destructive-action")
        self.stop_btn.set_no_show_all(True)
        for w in (self.scan_btn, self.new_btn, self.open_btn, self.import_btn, self.stop_btn):
            hb.pack_start(w)
        hb.pack_end(self._build_menu_button())
        self.save_btn = Gtk.Button(action_name="win.save", tooltip_text="Save the catalog (Ctrl+S)\n"
                                   "New and imported catalogs stay in a temporary file until saved.")
        self.save_btn.set_image(Gtk.Image.new_from_icon_name("document-save-symbolic", Gtk.IconSize.BUTTON))
        hb.pack_end(self.save_btn)
        return hb

    def _build_menu_button(self):
        menu = Gio.Menu()
        for text, action in (("New…", "win.new"), ("Open…", "win.open"), ("Import from WhereIsIt…", "win.import"),
                             ("Save…", "win.save-as"), ("Close", "win.close-catalog")):
            menu.append(text, action)
        tail = Gio.Menu()
        tail.append("Preferences", "win.preferences")
        menu.append_section(None, tail)
        tail = Gio.Menu()
        tail.append("Quit", "win.quit")
        menu.append_section(None, tail)
        mb = Gtk.MenuButton(menu_model=menu, tooltip_text="Menu")
        mb.set_image(Gtk.Image.new_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON))
        return mb

    def on_preferences(self):
        dlg = Gtk.Dialog(title="Preferences", transient_for=self, modal=True)
        dlg.add_button("Close", Gtk.ResponseType.CLOSE)
        g = Gtk.Grid(row_spacing=10, column_spacing=12, margin=16)
        self.c_thumbs = Gtk.CheckButton(label="Make a thumbnail of every image when scanning")
        self.c_thumbs.set_active(self.prefs.thumbnails)
        self.s_thumb = Gtk.SpinButton.new_with_range(48, 512, 16)
        self.s_thumb.set_value(self.prefs.thumb_size)
        self.combo_cp = Gtk.ComboBoxText()
        for key, text in CODEPAGES:
            self.combo_cp.append(key, text)
        self.combo_cp.set_active_id(self.prefs.codepage)
        g.attach(self.c_thumbs, 0, 0, 2, 1)
        g.attach(Gtk.Label(label="Thumbnail size (px)", xalign=1), 0, 1, 1, 1)
        g.attach(self.s_thumb, 1, 1, 1, 1)
        g.attach(Gtk.Label(label="Text encoding of imported catalogs", xalign=1), 0, 2, 1, 1)
        g.attach(self.combo_cp, 1, 2, 1, 1)
        for w, sig in ((self.c_thumbs, "toggled"), (self.s_thumb, "value-changed"), (self.combo_cp, "changed")):
            w.connect(sig, self.on_settings_changed)
        dlg.get_content_area().add(g)
        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def on_settings_changed(self, *_):
        self.prefs.thumbnails = self.c_thumbs.get_active()
        self.prefs.thumb_size = int(self.s_thumb.get_value())
        self.prefs.codepage = self.combo_cp.get_active_id() or "cp1251"
        self.prefs.save()

    # ------------------------------------------------------------------ pages
    def _source_combo(self):
        combo = Gtk.ComboBox(model=self.sources, id_column=0)
        cell = Gtk.CellRendererText()
        combo.pack_start(cell, True)
        combo.add_attribute(cell, "text", 1)
        combo.connect("changed", self.on_source_changed)
        self.source_combos.append(combo)
        return combo

    def _build_ready_page(self):
        """Start screen: what the app does and the recent catalogs. New / Open / Import sit under the tagline here and move
        to the header bar once a catalog is open, where Scan appears too."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, halign=Gtk.Align.CENTER,
                      valign=Gtk.Align.CENTER)
        title = Gtk.Label()
        title.set_markup('<span size="xx-large" weight="bold">Your disc catalogs</span>')
        sub = Gtk.Label(label="Scan CDs, DVDs and Blu-rays once, then browse and search them without the discs.")
        sub.get_style_context().add_class("dim-label")
        actions = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
        for icon, text, action in (("document-new-symbolic", "New catalog", "win.new"),
                                   ("document-open-symbolic", "Open catalog", "win.open"),
                                   ("gatalog-import-symbolic", "Import WhereIsIt catalog", "win.import")):
            b = labeled_button(icon, text, action_name=action)
            b.get_style_context().add_class("start-action")
            actions.pack_start(b, False, False, 0)
        self.ready_hint = Gtk.Label(no_show_all=True)
        self.ready_hint.get_style_context().add_class("dim-label")
        self.recent_title = Gtk.Label(xalign=0, no_show_all=True)
        self.recent_title.set_markup("<b>Recent catalogs</b>")
        self.recent_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, no_show_all=True)
        self.recent_list.get_style_context().add_class("recent-list")
        self.recent_list.connect("row-activated", lambda _l, row: self.open_catalog(row.path))
        recent = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=10)
        recent.set_size_request(460, -1)
        recent.pack_start(self.recent_title, False, False, 0)
        recent.pack_start(self.recent_list, False, False, 0)
        for w in (StartIcon(), title, sub, actions, self.ready_hint, recent):
            box.pack_start(w, False, False, 0)
        self.ready_box = box
        return box

    def refresh_recent(self):
        for ch in self.recent_list.get_children():
            self.recent_list.remove(ch)
        paths = [p for p in self.prefs.recent if os.path.exists(p)][:6]
        for p in paths:
            row = Gtk.ListBoxRow()
            row.path = p
            line = Gtk.Box(spacing=10, margin=8)
            line.pack_start(Gtk.Image.new_from_icon_name("folder-documents-symbolic", Gtk.IconSize.BUTTON), False, False, 0)
            name = Gtk.Label(label=os.path.splitext(os.path.basename(p))[0], xalign=0)
            where = Gtk.Label(label=os.path.dirname(p).replace(os.path.expanduser("~"), "~"), xalign=1, ellipsize=1)
            where.get_style_context().add_class("dim-label")
            line.pack_start(name, False, False, 0)
            line.pack_start(where, True, True, 0)
            row.add(line)
            row.show_all()          # the list is no_show_all, so show_all() on it would skip its rows
            self.recent_list.add(row)
        self.recent_title.set_visible(bool(paths))
        self.recent_list.set_visible(bool(paths))

    def _build_browser_page(self):
        # --- sidebar: tree of open catalogs
        self.tree_store = Gtk.TreeStore(str, str, GObject.TYPE_PYOBJECT)
        self.tree = Gtk.TreeView(model=self.tree_store, headers_visible=False, enable_search=False)
        col = Gtk.TreeViewColumn()
        pix = Gtk.CellRendererPixbuf()
        txt = Gtk.CellRendererText(ellipsize=3)
        col.pack_start(pix, False)
        col.pack_start(txt, True)
        col.add_attribute(pix, "icon-name", 1)
        col.add_attribute(txt, "text", 0)
        self.tree.append_column(col)
        self.tree.connect("row-expanded", self.on_row_expanded)
        self.tree.get_selection().connect("changed", self.on_tree_selected)
        self.tree.connect("button-press-event", self.on_tree_button)
        tree_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        tree_scroll.add(self.tree)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side.pack_start(tree_scroll, True, True, 0)
        src = Gtk.Box(spacing=6, margin=6)
        combo = self._source_combo()
        src.pack_start(combo, True, True, 0)
        refresh = Gtk.Button(action_name="win.refresh-drives", tooltip_text="Look for drives again (F5)")
        refresh.set_image(Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON))
        src.pack_start(refresh, False, False, 0)
        side.pack_start(Gtk.Separator(), False, False, 0)
        side.pack_start(src, False, False, 0)

        # --- toolbar: back / forward / up, path bar, search, view switch
        tb = Gtk.Box(spacing=4, margin=6)
        nav = Gtk.Box()
        nav.get_style_context().add_class("linked")
        for icon, action, tip in (("go-previous-symbolic", "win.back", "Back (Alt+Left)"),
                                  ("go-next-symbolic", "win.forward", "Forward (Alt+Right)"),
                                  ("go-up-symbolic", "win.up", "Up (Alt+Up)")):
            nav.pack_start(Gtk.Button(image=Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON),
                                      action_name=action, tooltip_text=tip), False, False, 0)
        tb.pack_start(nav, False, False, 0)
        self.pathbar = Gtk.Box()
        self.pathbar.get_style_context().add_class("linked")
        self.pathbar.get_style_context().add_class("pathbar")
        path_scroll = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, hscrollbar_policy=Gtk.PolicyType.EXTERNAL)
        path_scroll.add(self.pathbar)
        tb.pack_start(path_scroll, True, True, 0)
        self.target_btn = Gtk.Button(image=Gtk.Image.new_from_icon_name("find-location-symbolic", Gtk.IconSize.BUTTON),
                                     tooltip_text="Show the selected item in its folder", no_show_all=True,
                                     sensitive=False)
        self.target_btn.connect("clicked", self.on_target)
        tb.pack_start(self.target_btn, False, False, 0)
        self.search = Gtk.SearchEntry(placeholder_text="Search names in open catalogs", width_chars=26)
        self.search.connect("search-changed", self.on_search_changed)
        self.search.connect("stop-search", self.on_search_stop)
        tb.pack_start(self.search, False, False, 0)
        views = Gtk.Box()
        views.get_style_context().add_class("linked")
        self.btn_icons = Gtk.RadioButton(draw_indicator=False, tooltip_text="Icon view",
                                         image=Gtk.Image.new_from_icon_name("view-grid-symbolic", Gtk.IconSize.BUTTON))
        self.btn_list = Gtk.RadioButton(group=self.btn_icons, draw_indicator=False, tooltip_text="List view",
                                        image=Gtk.Image.new_from_icon_name("view-list-symbolic", Gtk.IconSize.BUTTON))
        views.pack_start(self.btn_icons, False, False, 0)
        views.pack_start(self.btn_list, False, False, 0)
        (self.btn_list if self.prefs.list_view else self.btn_icons).set_active(True)
        self.btn_icons.connect("toggled", self.on_view_toggled)
        tb.pack_start(views, False, False, 0)

        # --- content: one list store shared by an icon view and a list view
        self.store = Gtk.ListStore(GdkPixbuf.Pixbuf, str, str, str, str, str, GObject.TYPE_PYOBJECT, GObject.TYPE_INT64)
        self.iconview = Gtk.IconView(model=self.store, item_width=self.prefs.zoom + 54, margin=6, selection_mode=Gtk.SelectionMode.MULTIPLE)
        self.iconview.add_events(Gdk.EventMask.SCROLL_MASK)
        self.iconview.connect("scroll-event", self.on_scroll_zoom)
        self.iconview.set_pixbuf_column(0)
        self.iconview.set_text_column(1)
        self.iconview.connect("item-activated", self.on_icon_activated)
        self.iconview.connect("selection-changed", self.on_content_selection)
        self.iconview.connect("button-press-event", self.on_icon_button)
        self.listview = Gtk.TreeView(model=self.store, enable_search=True, search_column=1)
        self.listview.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        c = Gtk.TreeViewColumn(title="Name")
        c.set_expand(True)
        c.set_resizable(True)
        c.set_sort_column_id(1)
        p, t = Gtk.CellRendererPixbuf(), Gtk.CellRendererText(ellipsize=3)
        c.pack_start(p, False)
        c.pack_start(t, True)
        c.add_attribute(p, "pixbuf", 0)
        c.add_attribute(t, "text", 1)
        self.listview.append_column(c)
        for title, idx, sort in (("Size", 2, 7), ("Type", 3, 3), ("Modified", 4, 4), ("Details", 5, 5)):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(ellipsize=3), text=idx)
            col.set_resizable(True)
            col.set_sort_column_id(sort)
            self.listview.append_column(col)
        self.listview.connect("row-activated", self.on_row_activated)
        self.listview.get_selection().connect("changed", self.on_content_selection)
        self.listview.connect("button-press-event", self.on_list_button)
        self.content_stack = Gtk.Stack()
        for name, w in (("icons", self.iconview), ("list", self.listview)):
            sw = Gtk.ScrolledWindow()
            sw.add(w)
            self.content_stack.add_named(sw, name)

        self.status = Gtk.Label(xalign=0.5, ellipsize=3)
        self.progress = Gtk.ProgressBar(no_show_all=True, valign=Gtk.Align.CENTER, show_text=False)
        self.progress.set_size_request(160, -1)
        bar = Gtk.Box(spacing=8, margin=4)
        bar.pack_start(self.status, True, True, 0)
        bar.pack_end(self.progress, False, False, 0)
        self.zoom = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, ZOOM_MIN, ZOOM_MAX, 8)
        self.zoom.set_value(self.prefs.zoom)
        self.zoom.set_draw_value(False)
        self.zoom.set_size_request(120, -1)
        self.zoom.set_tooltip_text("Zoom (Ctrl+scroll)")
        self.zoom.connect("value-changed", self.on_zoom)
        self._zoom_timer = 0
        bar.pack_end(self.zoom, False, False, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        right.pack_start(tb, False, False, 0)
        right.pack_start(Gtk.Separator(), False, False, 0)
        right.pack_start(self.content_stack, True, True, 0)
        right.pack_start(Gtk.Separator(), False, False, 0)
        right.pack_start(bar, False, False, 0)
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.pack1(side, False, False)
        paned.pack2(right, True, False)
        paned.set_position(290)
        return paned

    # ------------------------------------------------------------------ catalogs: open / close / tree
    def open_catalog(self, path: str, quiet: bool = False, unsaved: bool = False) -> Cat | None:
        path = os.path.abspath(path)
        for c in self.cats:
            if c.path == path:
                self.reveal(Node("catalog", c))
                return c
        try:
            db = CatalogDB.open(path)
        except (ValueError, OSError) as e:
            if not quiet:
                self.error(f"Cannot open {path}: {e}")
            return None
        cat = Cat(path, db, saved=not unsaved)
        self.cats.append(cat)
        if cat.saved:
            self.remember(path)
        row = self.tree_store.append(None, [cat.label, "folder-documents", Node("catalog", cat)])
        self.fill_catalog_row(row, cat)
        self.update_ui()
        self.reveal(Node("catalog", cat))
        return cat

    def remember(self, path: str):
        if path not in self.prefs.open_catalogs:
            self.prefs.open_catalogs.append(path)
        self.prefs.recent = ([path] + [p for p in self.prefs.recent if p != path])[:12]
        self.prefs.save()

    def fill_catalog_row(self, row: Gtk.TreeIter, cat: Cat):
        while (ch := self.tree_store.iter_children(row)) is not None:
            self.tree_store.remove(ch)
        groups: dict[str, Gtk.TreeIter] = {}
        for d in cat.db.discs():
            parent = row
            if d.grp:
                if d.grp not in groups:
                    groups[d.grp] = self.tree_store.append(row, [d.grp, "folder", Node("group", cat, group=d.grp, name=d.grp)])
                parent = groups[d.grp]
            disc_row = self.tree_store.append(parent, [d.name, "media-optical", Node("disc", cat, d.id, group=d.grp, name=d.name, disc=d)])
            self.tree_store.append(disc_row, ["", "", None])           # placeholder: makes the expander appear

    def cat_row(self, cat: Cat) -> Gtk.TreeIter | None:
        it = self.tree_store.get_iter_first()
        while it:
            if self.tree_store[it][2].cat is cat:
                return it
            it = self.tree_store.iter_next(it)
        return None

    def on_row_expanded(self, _tv, it, _path):
        self.ensure_loaded(it)

    def ensure_loaded(self, it: Gtk.TreeIter):
        child = self.tree_store.iter_children(it)
        if child is None or self.tree_store[child][2] is not None:
            return
        node: Node = self.tree_store[it][2]
        self.tree_store.remove(child)
        if node.kind not in ("disc", "dir"):
            return
        for e, has_sub in node.cat.db.tree_children(node.disc_id, node.entry_id):
            row = self.tree_store.append(it, [e.name, "folder", Node("dir", node.cat, node.disc_id, e.id, node.group, e.name, e)])
            if has_sub:
                self.tree_store.append(row, ["", "", None])

    def find_child(self, it, pred) -> Gtk.TreeIter | None:
        ch = self.tree_store.iter_children(it)
        while ch:
            n = self.tree_store[ch][2]
            if n is not None and pred(n):
                return ch
            ch = self.tree_store.iter_next(ch)
        return None

    def reveal(self, node: Node, select: bool = True):
        """Expand the tree down to `node` and select it (which shows its content)."""
        it = self.cat_row(node.cat)
        if it is None:
            return
        if node.kind != "catalog":
            if node.group:
                it = self.find_child(it, lambda n: n.kind == "group" and n.group == node.group)
                if it is None:
                    return
                self.tree.expand_row(self.tree_store.get_path(it), False)
            it = self.find_child(it, lambda n: n.kind == "disc" and n.disc_id == node.disc_id) if node.kind != "group" else it
            if it is None:
                return
            if node.kind in ("dir", "file"):
                chain = node.cat.db.path_of(node.entry_id)
                if node.kind == "file":
                    chain = chain[:-1]
                for e in chain:
                    self.ensure_loaded(it)
                    self.tree.expand_row(self.tree_store.get_path(it), False)
                    nxt = self.find_child(it, lambda n, e=e: n.entry_id == e.id)
                    if nxt is None:
                        break
                    it = nxt
        path = self.tree_store.get_path(it)
        self.tree.expand_to_path(path)
        if select:
            self.tree.get_selection().select_path(path)
            self.tree.scroll_to_cell(path, None, True, 0.4, 0)

    def on_tree_selected(self, sel):
        model, it = sel.get_selected()
        if it is None or self._silent:
            return
        node = model[it][2]
        if node is not None:
            self.show(node)

    # ------------------------------------------------------------------ content
    def show(self, node: Node, push: bool = True):
        if push and self.node is not None and node_key(node) != node_key(self.node):
            self.back_stack.append(self.node)
            self.fwd_stack.clear()
        self.node = node
        self.search.handler_block_by_func(self.on_search_changed)
        self.search.set_text("")
        self.search.handler_unblock_by_func(self.on_search_changed)
        self.target_btn.hide()
        self.fill_content(self.rows_for(node))
        self.update_pathbar()
        self.update_ui()

    def rows_for(self, node: Node) -> list[Node]:
        cat, db = node.cat, node.cat.db
        out: list[Node] = []
        if node.kind in ("catalog", "group"):
            seen = set()
            for d in db.discs():
                if node.kind == "catalog" and d.grp:
                    if d.grp not in seen:
                        seen.add(d.grp)
                        out.append(Node("group", cat, group=d.grp, name=d.grp))
                elif node.kind == "catalog" or d.grp == node.group:
                    out.append(Node("disc", cat, d.id, group=d.grp, name=d.name, disc=d))
        else:
            for e in db.children(node.disc_id, node.entry_id):
                out.append(Node("dir" if e.is_dir else "file", cat, node.disc_id, e.id, node.group, e.name, e))
        return out

    def row_values(self, n: Node):
        if n.kind == "group":
            members = [d for d in n.cat.db.discs() if d.grp == n.group]
            return (themed_icon("folder", self.icon_px()), n.name, f"{len(members)} discs", "Group", "", "")
        if n.kind == "disc":
            d = n.disc
            return (themed_icon("media-optical", self.icon_px()), n.name, human_size(d.used_bytes), "Disc",
                    format_time(d.scanned_at, True), f"{d.file_count} files" + (f" · {d.label}" if d.label and d.label != d.name else ""))
        e = n.entry
        if e.is_dir:
            return (themed_icon("folder", self.icon_px()), n.name, human_size(e.size), "Folder", format_time(e.mtime), n.note)
        return (file_icon(n.name, self.icon_px()), n.name, human_size(e.size), (e.ext.upper() + " file") if e.ext else "File",
                format_time(e.mtime), n.note or (e.info.splitlines()[0] if e.info else ""))

    def icon_px(self) -> int:
        return LIST_PX if self.prefs.list_view else self.prefs.zoom

    def fill_content(self, nodes: list[Node]):
        self.thumb_token += 1
        self.iconview.set_model(None)
        self.listview.set_model(None)
        self.store.clear()
        todo = []
        for i, n in enumerate(nodes):
            pb, name, size, typ, mod, det = self.row_values(n)
            self.store.append([pb, name, size, typ, mod, det, n, n.entry.size if n.entry else (n.disc.used_bytes if n.disc else 0) or 0])
            if n.entry is not None and n.entry.has_thumb:
                todo.append((i, n))
        self.iconview.set_model(self.store)
        self.listview.set_model(self.store)
        if todo:
            GLib.idle_add(self.load_thumbs, self.thumb_token, todo, 0)
        self.update_status()

    def load_thumbs(self, token: int, todo: list, start: int) -> bool:
        if token != self.thumb_token:
            return False
        px = self.icon_px()
        for i, n in todo[start:start + 24]:
            data = n.cat.db.thumbnail(n.disc_id, n.entry_id)
            pb = pixbuf_from_bytes(data, px) if data else None
            if pb is not None:
                self.store[i][0] = pb
        if start + 24 < len(todo):
            GLib.idle_add(self.load_thumbs, token, todo, start + 24)
        return False

    def update_pathbar(self):
        for ch in self.pathbar.get_children():
            self.pathbar.remove(ch)
        n = self.node
        chain: list[Node] = []
        if n is not None:
            chain = [Node("catalog", n.cat, name=n.cat.name)]
            if n.group and n.kind != "catalog":
                chain.append(Node("group", n.cat, group=n.group, name=n.group))
            if n.kind in ("disc", "dir"):
                d = n.cat.db.disc(n.disc_id)
                chain.append(Node("disc", n.cat, n.disc_id, group=n.group, name=d.name, disc=d))
            if n.kind == "dir":
                for e in n.cat.db.path_of(n.entry_id):
                    chain.append(Node("dir", n.cat, n.disc_id, e.id, n.group, e.name, e))
        for i, c in enumerate(chain):
            b = Gtk.ToggleButton(label=c.name or "(unnamed)")
            b.set_active(i == len(chain) - 1)
            b.connect("clicked", lambda _b, c=c: self.reveal(c))
            self.pathbar.pack_start(b, False, False, 0)
        self.pathbar.show_all()

    def update_status(self):
        n = self.node
        sel = self.selected_nodes()
        if sel:
            files = [s for s in sel if s.kind == "file"]
            size = sum(s.entry.size for s in files)
            txt = f"{len(sel)} selected" + (f" ({human_size(size)})" if files else "")
        elif n is None:
            txt = ""
        elif n.kind == "catalog":
            d, f, s = n.cat.db.totals()
            txt = f"{d} discs, {f:,} files, {human_size(s)} in {n.cat.name}"
        elif n.kind in ("disc", "dir"):
            fo, fi, sz = n.cat.db.folder_summary(n.disc_id, n.entry_id)
            txt = f"{fo} folders, {fi} files ({human_size(sz)})"
        else:
            txt = f"{len(self.store)} items"
        self.status.set_text(txt)

    def selected_nodes(self) -> list[Node]:
        if self.content_stack.get_visible_child_name() == "list":
            model, paths = self.listview.get_selection().get_selected_rows()
            return [model[p][6] for p in paths]
        return [self.store[p][6] for p in self.iconview.get_selected_items()]

    def on_content_selection(self, *_):
        self.update_status()
        self.target_btn.set_sensitive(bool(self.search.get_text().strip()) and bool(self.selected_nodes()))

    def on_target(self, *_):
        sel = self.selected_nodes()
        if not sel:
            return
        p = self.parent_of(sel[0])
        if p is not None:
            self.reveal(p)

    def on_icon_activated(self, _v, path):
        self.activate(self.store[path][6])

    def on_row_activated(self, _v, path, _c):
        self.activate(self.store[path][6])

    def activate(self, n: Node):
        if n.kind == "file":
            if self.node is not None and self.node.kind == "search":
                pass
            self.show_properties(n)
        else:
            self.reveal(n)

    def on_view_toggled(self, *_):
        self.prefs.list_view = self.btn_list.get_active()
        self.prefs.save()
        self.apply_view()
        if self.node is not None:
            self.fill_content([r[6] for r in self.store] if self.search.get_text() else self.rows_for(self.node))

    def apply_view(self):
        self.content_stack.set_visible_child_name("list" if self.prefs.list_view else "icons")
        self.zoom.set_sensitive(not self.prefs.list_view)

    def on_zoom(self, scale):
        self.prefs.zoom = int(scale.get_value())
        self.iconview.set_item_width(self.prefs.zoom + 54)
        if self._zoom_timer:
            GLib.source_remove(self._zoom_timer)
        self._zoom_timer = GLib.timeout_add(120, self.apply_zoom)    # redraw once the slider rests

    def apply_zoom(self):
        self._zoom_timer = 0
        self.prefs.save()
        if len(self.store) and not self.prefs.list_view:
            self.fill_content([row[6] for row in self.store])      # same rows (or search results) at the new size
        return False

    def on_scroll_zoom(self, _w, ev):
        if not ev.state & Gdk.ModifierType.CONTROL_MASK or self.prefs.list_view:
            return False
        step = 8 if ev.direction == Gdk.ScrollDirection.UP else -8
        if ev.direction in (Gdk.ScrollDirection.UP, Gdk.ScrollDirection.DOWN):
            self.zoom.set_value(min(ZOOM_MAX, max(ZOOM_MIN, self.zoom.get_value() + step)))
        return True

    # ------------------------------------------------------------------ search
    def on_find(self):
        if self.stack.get_visible_child_name() == "browser":
            self.search.grab_focus()

    def on_search_changed(self, entry):
        text = entry.get_text().strip()
        self.target_btn.set_visible(bool(text))
        self.target_btn.set_sensitive(False)
        if not text:
            if self.node is not None:
                self.fill_content(self.rows_for(self.node))
            return
        nodes: list[Node] = []
        for cat in self.cats:
            for e, disc_name in cat.db.search(text, 300):
                nodes.append(Node("dir" if e.is_dir else "file", cat, e.disc_id, e.id, cat.db.disc(e.disc_id).grp, e.name, e,
                                  note=f"{cat.name} / {disc_name}"))
        self.fill_content(nodes)
        self.status.set_text(f"{len(nodes)} matches" + (" (first 300 per catalog)" if len(nodes) >= 300 else ""))

    def on_search_stop(self, *_):
        self.search.set_text("")
        self.target_btn.hide()
        self.iconview.grab_focus()

    # ------------------------------------------------------------------ navigation
    def go_back(self):
        if self.back_stack and self.node is not None:
            self.fwd_stack.append(self.node)
            self.reveal_no_push(self.back_stack.pop())

    def go_forward(self):
        if self.fwd_stack and self.node is not None:
            self.back_stack.append(self.node)
            self.reveal_no_push(self.fwd_stack.pop())

    def reveal_no_push(self, node: Node):
        self._silent = True
        try:
            self.reveal(node)
        finally:
            self._silent = False
        self.show(node, push=False)

    def parent_of(self, n: Node) -> Node | None:
        if n.kind == "catalog":
            return None
        if n.kind == "group":
            return Node("catalog", n.cat, name=n.cat.name)
        if n.kind == "disc":
            return Node("group", n.cat, group=n.group, name=n.group) if n.group else Node("catalog", n.cat, name=n.cat.name)
        e = n.entry or n.cat.db.entry(n.entry_id)
        if e.parent_id is None:
            d = n.cat.db.disc(n.disc_id)
            return Node("disc", n.cat, n.disc_id, group=n.group, name=d.name, disc=d)
        p = n.cat.db.entry(e.parent_id)
        return Node("dir", n.cat, n.disc_id, p.id, n.group, p.name, p)

    def go_up(self):
        if self.node is not None:
            p = self.parent_of(self.node)
            if p is not None:
                self.reveal(p)

    # ------------------------------------------------------------------ context menus, properties
    def on_tree_button(self, tv, ev):
        if ev.button != 3:
            return False
        hit = tv.get_path_at_pos(int(ev.x), int(ev.y))
        if not hit:
            return False
        tv.get_selection().select_path(hit[0])
        node = self.tree_store[hit[0]][2]
        if node is not None:
            self.popup([node], ev)
        return True

    def on_icon_button(self, view, ev):
        if ev.button != 3:
            return False
        path = view.get_path_at_pos(int(ev.x), int(ev.y))
        if path is None:
            return False
        if not view.path_is_selected(path):
            view.unselect_all()
            view.select_path(path)
        self.popup(self.selected_nodes(), ev)
        return True

    def on_list_button(self, tv, ev):
        if ev.button != 3:
            return False
        hit = tv.get_path_at_pos(int(ev.x), int(ev.y))
        if not hit:
            return False
        sel = tv.get_selection()
        if not sel.path_is_selected(hit[0]):
            sel.unselect_all()
            sel.select_path(hit[0])
        self.popup(self.selected_nodes(), ev)
        return True

    def popup(self, nodes: list[Node], ev):
        if not nodes:
            return
        n = nodes[0]
        menu = Gtk.Menu()

        def add(text, fn):
            it = Gtk.MenuItem(label=text)
            it.connect("activate", lambda *_: fn())
            menu.append(it)

        if n.kind != "file":
            add("Open", lambda: self.reveal(n))
        add("Properties", lambda: self.show_properties(n))
        if n.kind == "disc":
            add("Remove disc from catalog…", lambda: self.remove_disc(n))
        if n.kind == "catalog":
            add("Rename catalog…", lambda: self.rename_catalog(n.cat))
            add("Close catalog", lambda: self.close_catalog(n.cat))
        menu.show_all()
        menu.popup_at_pointer(ev)

    def rename_catalog(self, cat: Cat):
        dlg = Gtk.Dialog(title="Rename catalog", transient_for=self, modal=True)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Rename", Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        entry = Gtk.Entry(text=cat.name, activates_default=True, width_chars=36, margin=12)
        dlg.get_content_area().add(entry)
        dlg.show_all()
        ok = dlg.run() == Gtk.ResponseType.OK
        name = entry.get_text().strip()
        dlg.destroy()
        if not ok or not name or name == cat.name:
            return
        cat.db.set_meta("name", name)
        row = self.cat_row(cat)
        if row is not None:
            self.tree_store[row][0] = cat.label
        self.update_pathbar()
        self.update_status()

    def on_properties(self):
        sel = self.selected_nodes()
        n = sel[0] if sel else self.node
        if n is not None:
            self.show_properties(n)

    def show_properties(self, n: Node):
        rows: list[tuple[str, str]] = []
        db = n.cat.db
        thumb = None
        info = ""
        if n.kind == "catalog":
            d, f, s = db.totals()
            rows = [("Name", n.cat.name), ("File", n.cat.path), ("Discs", str(d)), ("Files", f"{f:,}"),
                    ("Used on discs", human_size(s)), ("Source", db.get_meta("source_file") or db.get_meta("source", "created here"))]
            if db.get_meta("user"):
                rows.append(("Owner", db.get_meta("user")))
        elif n.kind == "group":
            ds = [d for d in db.discs() if d.grp == n.group]
            rows = [("Group", n.group or ""), ("Discs", str(len(ds))), ("Files", f"{sum(d.file_count for d in ds):,}"),
                    ("Used", human_size(sum(d.used_bytes or 0 for d in ds)))]
        elif n.kind == "disc":
            d = db.disc(n.disc_id)
            rows = [("Name", d.name), ("Volume label", d.label), ("File system", d.fs), ("Scanned", format_time(d.scanned_at)),
                    ("Used", human_size(d.used_bytes)), ("Files", f"{d.file_count:,}"), ("Folders", f"{d.folder_count:,}"),
                    ("Group", d.grp or ""), ("Audio CD id", d.cd_id), ("Location", d.location),
                    ("Source", "imported from WhereIsIt" if d.source == "ctf" else f"scanned from {d.source_path}")]
            info = d.comment
        else:
            e = n.entry or db.entry(n.entry_id)
            disc = db.disc(e.disc_id)
            path = "/".join(p.name for p in db.path_of(e.id))
            rows = [("Name", e.name), ("Where", f"{disc.name} / {path}" if "/" in path else disc.name),
                    ("Type", "Folder" if e.is_dir else (e.ext.upper() + " file" if e.ext else "File")),
                    ("Size", f"{human_size(e.size)} ({e.size:,} bytes)"), ("Modified", format_time(e.mtime))]
            info = e.info
            if e.has_thumb:
                data = db.thumbnail(e.disc_id, e.id)
                thumb = pixbuf_from_bytes(data, 256) if data else None
        dlg = Gtk.Dialog(title="Properties", transient_for=self, modal=True)
        dlg.add_button("Close", Gtk.ResponseType.CLOSE)
        dlg.set_default_size(460, -1)
        area = dlg.get_content_area()
        area.set_spacing(10)
        area.set_border_width(14)
        if thumb is not None:
            area.pack_start(Gtk.Image.new_from_pixbuf(thumb), False, False, 0)
        g = Gtk.Grid(row_spacing=6, column_spacing=14)
        r = 0
        for k, v in rows:
            if not v:
                continue
            lab = Gtk.Label(label=k, xalign=1, yalign=0)
            lab.get_style_context().add_class("dim-label")
            val = Gtk.Label(label=v, xalign=0, selectable=True, wrap=True, max_width_chars=48)
            g.attach(lab, 0, r, 1, 1)
            g.attach(val, 1, r, 1, 1)
            r += 1
        area.pack_start(g, False, False, 0)
        if info:
            tv = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR, cursor_visible=False)
            tv.get_buffer().set_text(info)
            sw = Gtk.ScrolledWindow(min_content_height=90, max_content_height=240, propagate_natural_height=True)
            sw.set_shadow_type(Gtk.ShadowType.IN)
            sw.add(tv)
            area.pack_start(sw, True, True, 0)
        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def remove_disc(self, n: Node):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.CANCEL, text=f"Remove “{n.name}” from {n.cat.name}?")
        dlg.format_secondary_text("Only the catalog entry is deleted. Nothing on the disc is touched.")
        dlg.add_button("Remove", Gtk.ResponseType.OK)
        ok = dlg.run() == Gtk.ResponseType.OK
        dlg.destroy()
        if ok:
            n.cat.db.remove_disc(n.disc_id)
            self.refresh_catalog(n.cat)
            self.reveal(Node("catalog", n.cat, name=n.cat.name))

    def refresh_catalog(self, cat: Cat):
        row = self.cat_row(cat)
        if row is not None:
            self.fill_catalog_row(row, cat)
            self.tree.expand_row(self.tree_store.get_path(row), False)

    # ------------------------------------------------------------------ file dialogs
    def chooser(self, title, action, accept):
        dlg = Gtk.FileChooserDialog(title=title, transient_for=self, action=action)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, accept, Gtk.ResponseType.OK)
        return dlg

    def on_open(self):
        dlg = self.chooser("Open catalog", Gtk.FileChooserAction.OPEN, "Open")
        dlg.set_select_multiple(True)
        flt = Gtk.FileFilter()
        flt.set_name("Gatalog catalogs (*.gatalog)")
        flt.add_pattern("*.gatalog")
        dlg.add_filter(flt)
        paths = dlg.get_filenames() if dlg.run() == Gtk.ResponseType.OK else []
        dlg.destroy()
        for p in paths:
            self.open_catalog(p)

    def on_new_catalog(self) -> Cat | None:
        """An empty catalog in a temporary file; Save decides where it goes."""
        path = new_unsaved_path("New catalog")
        try:
            CatalogDB.create(path, "New catalog").close()
        except OSError as e:
            self.error(f"Cannot create a catalog: {e}")
            return None
        return self.open_catalog(path, unsaved=True)

    def current_catalog(self) -> Cat | None:
        return self.node.cat if self.node is not None else (self.cats[0] if self.cats else None)

    def ask_destination(self, cat: Cat) -> str | None:
        dlg = self.chooser("Save catalog" if not cat.saved else "Save a copy of the catalog", Gtk.FileChooserAction.SAVE, "Save")
        dlg.set_do_overwrite_confirmation(True)
        saved = [c.path for c in self.cats if c.saved]
        dlg.set_current_folder(cat.source_dir if cat.source_dir and os.path.isdir(cat.source_dir)
                               else os.path.dirname(saved[0]) if saved else os.path.expanduser("~"))
        dlg.set_current_name(cat.name + (".gatalog" if not cat.saved else " copy.gatalog"))
        dest = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if not dest:
            return None
        if not dest.endswith(".gatalog"):
            dest += ".gatalog"
        if any(os.path.abspath(dest) == c.path for c in self.cats):
            self.error("That file is an open catalog. Choose another file.")
            return None
        return dest

    def adopt(self, cat: Cat, dest: str):
        """The unsaved catalog now lives at `dest`: switch to it and drop the temporary file."""
        old = cat.path
        cat.db.close()
        cat.db = CatalogDB.open(dest)
        cat.path, cat.saved = dest, True
        delete_catalog_files(old)
        self.remember(dest)
        row = self.cat_row(cat)
        if row is not None:
            self.tree_store[row][0] = cat.label
        self.update_ui()

    def on_save(self):
        """Save the current catalog if it is new or imported (asks where); a saved catalog is already stored."""
        cat = self.current_catalog()
        if cat is not None and not cat.saved and not self.busy:
            self.save_catalog(cat, adopt=True)

    def on_save_copy(self):
        cat = self.current_catalog()
        if cat is not None and not self.busy:
            self.save_catalog(cat, adopt=not cat.saved)

    def save_catalog(self, cat: Cat, adopt: bool):
        dest = self.ask_destination(cat)
        if not dest:
            return
        self.set_busy(True, f"Saving {os.path.basename(dest)}…")

        def finished(_res, exc):
            self.set_busy(False)
            if exc:
                self.error(f"Could not save: {exc}")
                return
            if adopt:
                self.adopt(cat, dest)
            self.status.set_text(f"Saved {dest}")
        self.run_async(lambda _cancel: write_copy(cat.path, dest), finished)

    def resolve_unsaved(self, cat: Cat) -> bool:
        """Before closing: ask what to do with an unsaved catalog. False = the user cancelled."""
        if cat.saved:
            return True
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                text=f"Save “{cat.name}” before closing?")
        dlg.format_secondary_text("It has not been saved yet. If you discard it, it is gone.")
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Discard", Gtk.ResponseType.REJECT, "Save…", Gtk.ResponseType.OK)
        answer = dlg.run()
        dlg.destroy()
        if answer == Gtk.ResponseType.OK:
            dest = self.ask_destination(cat)
            if not dest:
                return False
            try:
                write_copy(cat.path, dest)
            except Exception as e:  # noqa: BLE001
                self.error(f"Could not save: {e}")
                return False
            self.adopt(cat, dest)
            return True
        return answer == Gtk.ResponseType.REJECT

    def on_close_catalog(self):
        if self.node is not None:
            self.close_catalog(self.node.cat)

    def close_catalog(self, cat: Cat):
        if not self.resolve_unsaved(cat):
            return
        row = self.cat_row(cat)
        if row is not None:
            self.tree_store.remove(row)
        cat.db.close()
        if not cat.saved:
            delete_catalog_files(cat.path)             # discarded
        self.cats.remove(cat)
        if cat.path in self.prefs.open_catalogs:
            self.prefs.open_catalogs.remove(cat.path)
            self.prefs.save()
        self.node = None
        self.back_stack.clear()
        self.fwd_stack.clear()
        self.store.clear()
        if self.cats:
            # not just reveal(): when that row is already selected the tree emits no change, and no node would be shown
            self.reveal_no_push(Node("catalog", self.cats[0]))
        self.update_ui()

    # ------------------------------------------------------------------ import
    def on_import(self):
        if self.busy:
            return
        dlg = self.chooser("Import WhereIsIt catalogs", Gtk.FileChooserAction.OPEN, "Import")
        dlg.set_select_multiple(True)
        flt = Gtk.FileFilter()
        flt.set_name("WhereIsIt catalogs (*.ctf, *.bak)")
        for pat in ("*.ctf", "*.CTF", "*.bak", "*.BAK"):
            flt.add_pattern(pat)
        dlg.add_filter(flt)
        paths = dlg.get_filenames() if dlg.run() == Gtk.ResponseType.OK else []
        dlg.destroy()
        if paths:
            self.import_files(paths)

    def import_files(self, paths: list[str]):
        """Convert each .ctf into a temporary catalog; Save decides where it goes."""
        jobs = [(p, new_unsaved_path(os.path.splitext(os.path.basename(p))[0])) for p in paths]
        codepage = self.prefs.codepage
        self.set_busy(True, "Importing…")

        def work(cancel):
            done = []
            for i, (src, out) in enumerate(jobs):
                base = os.path.basename(src)

                def prog(msg, frac, i=i, base=base):
                    f = -1 if frac < 0 else (i + frac) / len(jobs)
                    GLib.idle_add(self.set_progress, f"{base}: {msg}", f)
                import_ctf(src, out, codepage, prog, cancel)
                done.append(out)
            return done

        def finished(res, exc):
            self.set_busy(False)
            if exc:
                self.error(f"Import failed: {exc}")
                return
            for (src, _), out in zip(jobs, res):
                cat = self.open_catalog(out, unsaved=True)
                if cat is not None:
                    cat.source_dir = os.path.dirname(os.path.abspath(src))
        self.run_async(work, finished)

    # ------------------------------------------------------------------ scan
    def reload_drives(self):
        keep = self._source_id
        self.sources.clear()
        for d in drives.list_drives():
            media = drives.inspect(d.device)
            what = {"none": "no disc", "audio": "audio CD (not supported)", "data": media.label or "data disc"}[media.kind]
            self.sources.append([f"dev:{d.device}", f"{d.name} — {what}"])
        if self.folder:
            self.sources.append([FOLDER, f"Folder: {os.path.basename(self.folder.rstrip('/')) or self.folder}"])
        self.sources.append([CHOOSE, "Choose folder…"])
        self.set_source(keep if keep and any(r[0] == keep for r in self.sources) else self.sources[0][0] if len(self.sources) > 1 else CHOOSE)

    def set_source(self, sid):
        self._source_id = sid if sid != CHOOSE else self._source_id
        for c in self.source_combos:
            c.handler_block_by_func(self.on_source_changed)
            c.set_active_id(self._source_id)
            c.handler_unblock_by_func(self.on_source_changed)

    def on_source_changed(self, combo):
        sid = combo.get_active_id()
        if sid is None:
            return
        if sid != CHOOSE:
            self.set_source(sid)
            return
        previous = self._source_id
        path = self.choose_folder()
        if path:
            self.folder = path
            self.reload_drives()
            self.set_source(FOLDER)
        else:
            self.set_source(previous)

    def choose_folder(self):
        dlg = self.chooser("Choose a folder to catalogue", Gtk.FileChooserAction.SELECT_FOLDER, "Choose")
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        return path

    def on_active_changed(self, *_):
        if self.is_active() and not self.busy and self.stack.get_visible_child_name() == "browser":
            self.reload_drives()

    def target_catalog(self) -> Cat | None:
        if self.node is not None:
            return self.node.cat
        if self.cats:
            return self.cats[0]
        return self.on_new_catalog()

    def ask_name(self, default: str) -> str | None:
        dlg = Gtk.Dialog(title="Disc name", transient_for=self, modal=True)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Scan", Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_border_width(14)
        box.set_spacing(8)
        box.pack_start(Gtk.Label(label="Name of this disc in the catalog:", xalign=0), False, False, 0)
        entry = Gtk.Entry(text=default, activates_default=True, width_chars=40)
        box.pack_start(entry, False, False, 0)
        dlg.show_all()
        ok = dlg.run() == Gtk.ResponseType.OK
        name = entry.get_text().strip()
        dlg.destroy()
        return name if ok and name else None

    def on_scan(self):
        if self.busy:
            return
        sid = self._source_id
        if sid and sid.startswith("dev:"):
            title = next((r[1] for r in self.sources if r[0] == sid), sid)
            self.scan_source(device=sid[4:], title=title)
        elif sid == FOLDER and self.folder:
            self.scan_source(path=self.folder)
        else:
            path = self.choose_folder()
            if path:
                self.folder = path
                self.reload_drives()
                self.set_source(FOLDER)
                self.scan_source(path=path)

    def scan_source(self, device: str | None = None, path: str | None = None, title: str = ""):
        label = ""
        if device:
            media = drives.inspect(device)
            if media.kind == "none":
                return self.error(f"There is no disc in {title.split(' — ')[0]}.")
            if media.kind == "audio":
                return self.error("Audio CDs are not supported.")
            label = media.label
        name = self.ask_name(label or os.path.basename((path or "").rstrip("/")) or "Disc")
        if not name:
            return
        cat = self.target_catalog()
        if cat is None:
            return
        opts = dict(thumbnails=self.prefs.thumbnails, thumb_size=self.prefs.thumb_size)
        self.set_busy(True, "Scanning…")

        def work(cancel):
            where = path
            fs = ""
            if device:
                media = drives.inspect(device)
                where = media.mount or drives.mount(device, cancel)
                out = drives._run(["findmnt", "-n", "-o", "FSTYPE", where]).strip()
                fs = {"iso9660": "CDFS", "udf": "UDF"}.get(out, out.upper())
            db = CatalogDB.open(cat.path)
            try:
                return scan_folder(db, where, name, label=label, fs=fs,
                                   progress=lambda m, f: GLib.idle_add(self.set_progress, m, f), cancel=cancel, **opts)
            finally:
                db.close()

        def finished(disc_id, exc):
            self.set_busy(False)
            if exc:
                self.error(f"Scan failed: {exc}")
                return
            self.refresh_catalog(cat)
            d = cat.db.disc(disc_id)
            self.reveal(Node("disc", cat, d.id, group=d.grp, name=d.name, disc=d))
            if device:
                self.reload_drives()
        self.run_async(work, finished)

    # ------------------------------------------------------------------ busy state, background work
    def set_progress(self, text: str, frac: float):
        if not self.busy:
            return False
        self.ready_hint.set_text(text)
        self.status.set_text(text)
        if frac < 0:
            self.progress.pulse()
        else:
            self.progress.set_fraction(min(1.0, frac))
        return False

    def set_busy(self, busy: bool, message: str = ""):
        self.busy = busy
        self.ready_box.set_sensitive(not busy)
        self.stop_btn.set_visible(busy)
        self.scan_btn.set_sensitive(not busy)
        for b in (self.new_btn, self.open_btn, self.import_btn, self.save_btn):
            b.set_sensitive(not busy)
        self.progress.set_visible(busy)
        self.ready_hint.set_visible(busy)
        if busy:
            self.stop_btn.spinner.start()
            self.progress.set_fraction(0)
            self.ready_hint.set_text(message)
            self.status.set_text(message)
        else:
            self.stop_btn.spinner.stop()
            self.update_status()
        win = self.get_window()
        if win:
            win.set_cursor(Gdk.Cursor.new_from_name(Gdk.Display.get_default(), "wait") if busy else None)

    def run_async(self, work, done):
        self.job_token += 1
        token, cancel = self.job_token, threading.Event()
        self.cancel = cancel

        def target():
            try:
                res, exc = work(cancel), None
            except (Cancelled, JobCancelled):
                GLib.idle_add(lambda: (self.set_busy(False), False)[1])
                return
            except Exception as e:  # noqa: BLE001 - reported to the user in done()
                res, exc = None, e
            if token == self.job_token:
                GLib.idle_add(lambda: (done(res, exc), False)[1] if token == self.job_token else False)
        threading.Thread(target=target, daemon=True).start()

    def on_stop(self):
        if not self.busy:
            return
        if self.cancel:
            self.cancel.set()
        self.job_token += 1
        self.set_busy(False)

    # ------------------------------------------------------------------ misc
    def update_ui(self):
        has = bool(self.cats)
        self.stack.set_visible_child_name("browser" if has else "ready")
        self.scan_btn.set_visible(has)
        for b in (self.new_btn, self.open_btn, self.import_btn):
            b.set_visible(False)        # on the start page they are in the page body, otherwise in the menu
        if not has:
            self.refresh_recent()
        if has:
            self.apply_view()
        for name in ("back", "forward", "up", "find", "properties", "close-catalog", "save-as"):
            self.actions[name].set_enabled(has)
        cur = self.node.cat if self.node is not None else None
        self.actions["save"].set_enabled(cur is not None and not cur.saved)

    def error(self, msg: str):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.ERROR,
                                buttons=Gtk.ButtonsType.CLOSE, text=str(msg))
        dlg.run()
        dlg.destroy()

    def on_close(self, *_):
        for c in list(self.cats):
            if not self.resolve_unsaved(c):
                return True                              # cancelled: keep the window open
        if self.cancel:
            self.cancel.set()
        for c in self.cats:
            c.db.close()
        return False


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.gatalog.Gatalog",
                         flags=Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.NON_UNIQUE)

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_from_file(ICON_FILE)
        Gtk.IconTheme.get_default().append_search_path(ICON_DIR)   # our own symbolic icons (hicolor layout)

    def do_activate(self):
        (self.props.active_window or Window(self)).present()

    def do_open(self, files, n, hint):
        win = self.props.active_window or Window(self)
        ctf = [f.get_path() for f in files if f.get_path().lower().endswith((".ctf", ".bak"))]
        for f in files:
            if f.get_path().lower().endswith(".gatalog"):
                win.open_catalog(f.get_path())
        win.present()
        if ctf:
            GLib.idle_add(lambda: (win.import_files(ctf), False)[1])


def main() -> int:
    return App().run(sys.argv)
