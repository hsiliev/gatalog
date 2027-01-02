"""GTK 4 front end. Start screen and header like gInlay (Scan, drive selector, preferences in the menu); once a catalog
is open the window turns into a file browser: open catalogs and their discs/folders in a tree on the left, the
content of the selected folder on the right (icon or list view, thumbnails where the catalog has them)."""
from __future__ import annotations

import os
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import dialogs, drives, model  # noqa: E402
from .content import LIST_PX, Content  # noqa: E402
from .db import CatalogDB, delete_catalog_files, new_unsaved_path, write_copy  # noqa: E402
from .importer import Cancelled, count_entries, import_ctf, scan_folder, update_disc  # noqa: E402
from .jobs import Cancelled as JobCancelled  # noqa: E402
from .model import Cat, Node  # noqa: E402
from .prefs import Prefs  # noqa: E402
from .sidebar import Sidebar  # noqa: E402
from .widgets import (APP_ICON, box, clear_box, icon_button, labeled_button, popup_menu, set_margins,  # noqa: E402
                      setup_display)

ZOOM_MIN, ZOOM_MAX = 32, 192
CHOOSE = "choose"
FOLDER = "folder"
START_ACTIONS = (("document-new-symbolic", "New catalog", "win.new"),
                 ("document-open-symbolic", "Open catalog", "win.open"),
                 ("gatalog-import-symbolic", "Import WhereIsIt catalog", "win.import"))


def _source_entries(folder: str | None) -> list[tuple]:
    """(id, text) of what can be scanned: the drives, the chosen folder, and the way to choose one."""
    entries = []
    for d in drives.list_drives():
        media = drives.inspect(d.device)
        what = {"none": "no disc", "audio": "audio CD (not supported)", "data": media.label or "data disc"}[media.kind]
        entries.append((f"dev:{d.device}", f"{d.name} — {what}"))
    if folder:
        entries.append((FOLDER, f"Folder: {os.path.basename(folder.rstrip('/')) or folder}"))
    if not entries:     # the selector always has a choice made: without this "Choose folder…" could not be picked
        entries.append((None, "No optical drive"))
    return entries + [(CHOOSE, "Choose folder…")]


def _mounted(device: str, cancel) -> tuple[str, str]:
    """(mount point, file system name) of the disc in `device`, mounting it if needed."""
    media = drives.inspect(device)
    where = media.mount or drives.mount(device, cancel)
    fs = drives._run(["findmnt", "-n", "-o", "FSTYPE", where]).strip()
    return where, {"iso9660": "CDFS", "udf": "UDF"}.get(fs, fs.upper())


def _scan(db_path: str, device: str | None, path: str | None, name: str, cancel, update: int | None = None,
          label: str = "", replace: int | None = None, **options) -> int:
    """Scan into a new disc, or `replace` one with it, or only add to the disc `update` what it lacks."""
    where, fs = _mounted(device, cancel) if device else (path, "")
    db = CatalogDB.open(db_path)
    try:
        if update is not None:
            return update_disc(db, update, where, cancel=cancel, **options)
        return scan_folder(db, where, name, label=label, fs=fs, replace=replace, cancel=cancel, **options)
    finally:
        db.close()


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Gatalog", default_width=1180, default_height=760)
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
        self.source_ids: list = []
        self._source_id = None
        self._zoom_timer = 0
        self._quit_confirmed = False

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._build_ready_page(), "ready")
        self.stack.add_named(self._build_browser_page(), "browser")
        self.set_child(self.stack)
        self.set_titlebar(self._build_header())
        self._add_actions()
        self.reload_drives()
        self.connect("notify::is-active", self.on_active_changed)
        self.connect("close-request", self.on_close_request)
        self.update_ui()
        self._reopen()

    def _reopen(self):
        for path in list(self.prefs.open_catalogs):
            if os.path.exists(path):
                self.open_catalog(path, quiet=True)
            else:
                self.prefs.open_catalogs.remove(path)

    # ------------------------------------------------------------------ actions, header
    def _add_actions(self):
        app = self.get_application()
        table = (
            ("scan", self.on_scan, "<Control>r"), ("stop", self.on_stop, None),
            ("new", self.on_new_catalog, "<Control>n"), ("open", self.on_open, "<Control>o"),
            ("import", self.on_import, "<Control>i"), ("save", self.on_save, "<Control>s"),
            ("save-as", self.on_save_copy, "<Control><Shift>s"), ("preferences", self.on_preferences, "<Control>comma"),
            ("close-catalog", self.on_close_catalog, "<Control>w"),
            ("back", self.go_back, "<Alt>Left"), ("forward", self.go_forward, "<Alt>Right"),
            ("up", self.go_up, "<Alt>Up"), ("find", self.on_find, "<Control>f"),
            ("properties", self.on_properties, "<Alt>Return"),
            ("refresh-drives", self.reload_drives, "F5"), ("quit", self.close, "<Control>q"),
        )
        for name, fn, accel in table:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda _a, _p, fn=fn: fn())
            self.add_action(act)
            self.actions[name] = act
            if accel:
                app.set_accels_for_action(f"win.{name}", [accel])

    def _build_header(self):
        hb = Gtk.HeaderBar()
        self.scan_btn = labeled_button("drive-optical-symbolic", "Scan", action_name="win.scan",
                                       tooltip_text="Scan the selected drive or folder into a catalog (Ctrl+R)")
        self.scan_btn.add_css_class("scan-button")
        self.stop_btn = labeled_button(None, "Stop", spinner=True, action_name="win.stop", tooltip_text="Stop",
                                       visible=False)
        self.stop_btn.add_css_class("destructive-action")
        hb.pack_start(self.scan_btn)
        hb.pack_start(self.stop_btn)
        hb.pack_end(self._build_menu_button())
        hb.pack_end(icon_button("document-save-symbolic", "Save the catalog (Ctrl+S)\n"
                                "New and imported catalogs stay in a temporary file until saved.", "win.save"))
        return hb

    def _build_menu_button(self):
        menu = Gio.Menu()
        for text, action in (("New…", "win.new"), ("Open…", "win.open"), ("Import from WhereIsIt…", "win.import"),
                             ("Save…", "win.save-as"), ("Close", "win.close-catalog")):
            menu.append(text, action)
        for text, action in (("Preferences", "win.preferences"), ("Quit", "win.quit")):
            section = Gio.Menu()
            section.append(text, action)
            menu.append_section(None, section)
        return Gtk.MenuButton(menu_model=menu, icon_name="open-menu-symbolic", tooltip_text="Menu")

    def on_preferences(self):
        dialogs.preferences(self, self.prefs)

    # ------------------------------------------------------------------ pages
    def _build_ready_page(self):
        """Start screen: what the app does, New / Open / Import and the recent catalogs."""
        glyph = Gtk.Image(icon_name=APP_ICON, pixel_size=160)
        title = Gtk.Label(use_markup=True, label='<span size="xx-large" weight="bold">Your disc catalogs</span>')
        sub = Gtk.Label(label="Scan CDs, DVDs and Blu-rays once, then browse and search them without the discs.",
                        css_classes=["dim-label"])
        actions = box(spacing=10, halign=Gtk.Align.CENTER)
        for icon, text, action in START_ACTIONS:
            button = labeled_button(icon, text, action_name=action)
            button.add_css_class("start-action")
            actions.append(button)
        self.ready_hint = Gtk.Label(visible=False, css_classes=["dim-label"])
        self.ready_box = box(glyph, title, sub, actions, self.ready_hint, self._build_recent(), vertical=True,
                             spacing=18, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        return self.ready_box

    def _build_recent(self):
        self.recent_title = Gtk.Label(xalign=0, use_markup=True, label="<b>Recent catalogs</b>")
        self.recent_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.recent_list.add_css_class("recent-list")
        self.recent_list.connect("row-activated", lambda _l, row: self.open_catalog(row.path))
        recent = box(self.recent_title, self.recent_list, vertical=True, spacing=6, margin_top=10)
        recent.set_size_request(460, -1)
        return recent

    def refresh_recent(self):
        self.recent_list.remove_all()
        paths = [p for p in self.prefs.recent if os.path.exists(p)][:6]
        for p in paths:
            name = Gtk.Label(label=os.path.splitext(os.path.basename(p))[0], xalign=0)
            where = Gtk.Label(label=os.path.dirname(p).replace(os.path.expanduser("~"), "~"), xalign=1, hexpand=True,
                              ellipsize=Pango.EllipsizeMode.START, css_classes=["dim-label"])
            line = box(Gtk.Image(icon_name="folder-documents-symbolic"), name, where, spacing=10)
            set_margins(line, 8)
            row = Gtk.ListBoxRow(child=line)
            row.path = p
            self.recent_list.append(row)
        self.recent_title.set_visible(bool(paths))
        self.recent_list.set_visible(bool(paths))

    def _build_sidebar(self):
        self.sidebar = Sidebar(self.show, self.popup)
        self.source_list = Gtk.StringList()
        self.source = Gtk.DropDown(model=self.source_list, hexpand=True)
        self.source.connect("notify::selected", self.on_source_changed)
        refresh = icon_button("view-refresh-symbolic", "Look for drives again (F5)", "win.refresh-drives")
        src = box(self.source, refresh, spacing=6)
        set_margins(src, 6)
        return box(self.sidebar.widget, Gtk.Separator(), src, vertical=True)

    def _build_toolbar(self):
        """Back / forward / up, path bar, search, view switch."""
        nav = box(*(icon_button(icon, tip, action) for icon, action, tip in (
            ("go-previous-symbolic", "win.back", "Back (Alt+Left)"),
            ("go-next-symbolic", "win.forward", "Forward (Alt+Right)"),
            ("go-up-symbolic", "win.up", "Up (Alt+Up)"))), classes=["linked"])
        self.pathbar = box(classes=["linked", "pathbar"])
        path_scroll = Gtk.ScrolledWindow(child=self.pathbar, vscrollbar_policy=Gtk.PolicyType.NEVER,
                                         hscrollbar_policy=Gtk.PolicyType.EXTERNAL, hexpand=True)
        self.target_btn = icon_button("find-location-symbolic", "Show the selected item in its folder")
        self.target_btn.set_visible(False)
        self.target_btn.set_sensitive(False)
        self.target_btn.connect("clicked", self.on_target)
        self.search = Gtk.SearchEntry(placeholder_text="Search names in open catalogs", width_chars=26)
        self.search.connect("search-changed", self.on_search_changed)
        self.search.connect("stop-search", self.on_search_stop)
        toolbar = box(nav, path_scroll, self.target_btn, self.search, self._build_view_switch(), spacing=4)
        set_margins(toolbar, 6)
        return toolbar

    def _build_view_switch(self):
        self.btn_icons = Gtk.ToggleButton(icon_name="view-grid-symbolic", tooltip_text="Icon view")
        self.btn_list = Gtk.ToggleButton(icon_name="view-list-symbolic", tooltip_text="List view",
                                         group=self.btn_icons)
        (self.btn_list if self.prefs.list_view else self.btn_icons).set_active(True)
        self.btn_icons.connect("toggled", self.on_view_toggled)
        return box(self.btn_icons, self.btn_list, classes=["linked"])

    def _build_statusbar(self):
        self.status = Gtk.Label(xalign=0.5, ellipsize=Pango.EllipsizeMode.END, hexpand=True)
        self.progress = Gtk.ProgressBar(visible=False, valign=Gtk.Align.CENTER)
        self.progress.set_size_request(160, -1)
        self.percent = Gtk.Label(visible=False, width_chars=4, xalign=1, css_classes=["dim-label", "numeric"])
        self.zoom = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, ZOOM_MIN, ZOOM_MAX, 8)
        self.zoom.set_value(self.prefs.zoom)
        self.zoom.set_draw_value(False)
        self.zoom.set_size_request(120, -1)
        self.zoom.set_tooltip_text("Zoom (Ctrl+scroll)")
        self.zoom.connect("value-changed", self.on_zoom)
        bar = box(self.status, self.zoom, self.progress, self.percent, spacing=8)
        set_margins(bar, 4)
        return bar

    def _build_browser_page(self):
        side = self._build_sidebar()
        self.content = Content(self.activate, self.on_content_selection, self.popup)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL,
                                           propagation_phase=Gtk.PropagationPhase.CAPTURE)
        scroll.connect("scroll", lambda c, _dx, dy: self.on_scroll_zoom(c.get_current_event_state(), dy))
        self.content.widget.add_controller(scroll)
        right = box(self._build_toolbar(), Gtk.Separator(), self.content.widget, Gtk.Separator(),
                    self._build_statusbar(), vertical=True)
        self.browser = box(Gtk.Paned(start_child=side, end_child=right, position=290, hexpand=True,
                                     resize_start_child=False, shrink_start_child=False, shrink_end_child=False))
        return self.browser

    # ------------------------------------------------------------------ catalogs: open / close
    def open_catalog(self, path: str, quiet: bool = False, unsaved: bool = False) -> Cat | None:
        path = os.path.abspath(path)
        for c in self.cats:
            if c.path == path:
                self.reveal(model.catalog_node(c))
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
        self.sidebar.add(cat)
        self.update_ui()
        self.reveal(model.catalog_node(cat))
        return cat

    def remember(self, path: str):
        if path not in self.prefs.open_catalogs:
            self.prefs.open_catalogs.append(path)
        self.prefs.recent = ([path] + [p for p in self.prefs.recent if p != path])[:12]
        self.prefs.save()

    # ------------------------------------------------------------------ content
    def show(self, node: Node, push: bool = True):
        if push and self.node is not None and model.node_key(node) != model.node_key(self.node):
            self.back_stack.append(self.node)
            self.fwd_stack.clear()
        self.node = node
        self.clear_search()
        self.fill_content(model.children_of(node))
        self.update_pathbar()
        self.update_ui()

    def reveal(self, node: Node, push: bool = True):
        """Show `node` and select it in the tree."""
        self.sidebar.reveal(node)
        self.show(node, push)

    def icon_px(self) -> int:
        return LIST_PX if self.prefs.list_view else self.prefs.zoom

    def fill_content(self, nodes: list[Node]):
        self.content.show(nodes, self.icon_px())
        self.update_status()

    def pathbar_buttons(self) -> list:
        buttons, child = [], self.pathbar.get_first_child()
        while child is not None:
            buttons.append(child)
            child = child.get_next_sibling()
        return buttons

    def pathbar_labels(self) -> list[str]:
        return [b.get_label() for b in self.pathbar_buttons()]

    def update_pathbar(self):
        clear_box(self.pathbar)
        chain = model.chain_of(self.node)
        for i, node in enumerate(chain):
            button = Gtk.ToggleButton(label=node.name or "(unnamed)", active=i == len(chain) - 1)
            button.connect("clicked", lambda _b, node=node: self.reveal(node))
            self.pathbar.append(button)

    def update_status(self):
        self.status.set_label(model.status_text(self.node, self.content.selected(), len(self.content)))

    def on_content_selection(self):
        self.update_status()
        searching = bool(self.search.get_text().strip())
        self.target_btn.set_sensitive(searching and bool(self.content.selected()))

    def on_target(self, *_):
        if sel := self.content.selected():
            if (parent := model.parent_of(sel[0])) is not None:
                self.reveal(parent)

    def activate(self, node: Node):
        if node.kind == "file":
            self.show_properties(node)
        else:
            self.reveal(node)

    def on_view_toggled(self, *_):
        self.prefs.list_view = not self.btn_icons.get_active()    # the old button is released first
        self.prefs.save()
        self.apply_view()
        if self.node is not None:
            searching = self.search.get_text()
            self.fill_content(self.content.nodes() if searching else model.children_of(self.node))

    def apply_view(self):
        self.content.set_list(self.prefs.list_view)
        self.zoom.set_sensitive(not self.prefs.list_view)

    def on_zoom(self, scale):
        self.prefs.zoom = int(scale.get_value())
        if self._zoom_timer:
            GLib.source_remove(self._zoom_timer)
        self._zoom_timer = GLib.timeout_add(120, self.apply_zoom)    # redraw once the slider rests

    def apply_zoom(self):
        self._zoom_timer = 0
        self.prefs.save()
        if len(self.content) and not self.prefs.list_view:
            self.fill_content(self.content.nodes())      # same rows (or search results) at the new size
        return False

    def on_scroll_zoom(self, state: Gdk.ModifierType, dy: float) -> bool:
        if not state & Gdk.ModifierType.CONTROL_MASK or self.prefs.list_view:
            return False
        step = 8 * ((dy < 0) - (dy > 0))
        self.zoom.set_value(min(ZOOM_MAX, max(ZOOM_MIN, self.zoom.get_value() + step)))
        return True

    # ------------------------------------------------------------------ search
    def on_find(self):
        if self.stack.get_visible_child_name() == "browser":
            self.search.grab_focus()

    def clear_search(self):
        self.search.handler_block_by_func(self.on_search_changed)
        self.search.set_text("")
        self.search.handler_unblock_by_func(self.on_search_changed)
        self.target_btn.set_visible(False)

    def on_search_changed(self, entry):
        text = entry.get_text().strip()
        self.target_btn.set_visible(bool(text))
        self.target_btn.set_sensitive(False)
        if text:
            nodes, status = model.search(self.cats, text)
            self.fill_content(nodes)
            self.status.set_label(status)
        elif self.node is not None:
            self.fill_content(model.children_of(self.node))

    def on_search_stop(self, *_):
        self.search.set_text("")
        self.target_btn.set_visible(False)
        self.content.focus()

    # ------------------------------------------------------------------ navigation
    def go_back(self):
        self._step(self.back_stack, self.fwd_stack)

    def go_forward(self):
        self._step(self.fwd_stack, self.back_stack)

    def _step(self, source: list, other: list):
        """Move through history: show the last node of `source`, remembering the current one in `other`."""
        if source and self.node is not None:
            other.append(self.node)
            self.reveal(source.pop(), push=False)

    def go_up(self):
        if self.node is not None:
            if (parent := model.parent_of(self.node)) is not None:
                self.reveal(parent)

    # ------------------------------------------------------------------ context menus, properties
    def menu_entries(self, nodes: list[Node]) -> list[tuple]:
        if not nodes:
            return []
        n = nodes[0]
        entries = [] if n.kind == "file" else [("Open", lambda: self.reveal(n))]
        entries.append(("Properties", lambda: self.show_properties(n)))
        if n.kind == "disc":
            entries.append(("Remove disc from catalog…", lambda: self.remove_disc(n)))
        if n.kind == "catalog":
            entries.append(("Rename catalog…", lambda: self.rename_catalog(n.cat)))
            entries.append(("Close catalog", lambda: self.close_catalog(n.cat)))
        return entries

    def popup(self, nodes: list[Node], widget, x: float, y: float):
        if entries := self.menu_entries(nodes):
            popup_menu(self.browser, widget, x, y, entries)

    def rename_catalog(self, cat: Cat):
        dialogs.ask_text(self, "Rename catalog", "Name of the catalog:", cat.name, "Rename",
                         lambda name: self._renamed(cat, name))

    def _renamed(self, cat: Cat, name: str):
        if name == cat.name:
            return
        cat.db.set_meta("name", name)
        self.sidebar.relabel(cat)
        self.update_pathbar()
        self.update_status()

    def on_properties(self):
        sel = self.content.selected()
        n = sel[0] if sel else self.node
        if n is not None:
            self.show_properties(n)

    def show_properties(self, n: Node):
        dialogs.properties(self, model.properties(n))

    def remove_disc(self, n: Node):
        dialogs.alert(self, f"Remove “{n.name}” from {n.cat.name}?",
                      "Only the catalog entry is deleted. Nothing on the disc is touched.", ["Cancel", "Remove"], 0,
                      lambda answer: self._remove_answered(n, answer))

    def _forget_history(self):
        self.node = None
        self.back_stack.clear()
        self.fwd_stack.clear()

    def _remove_answered(self, n: Node, answer: int):
        if answer == 1:
            n.cat.db.remove_disc(n.disc_id)
            self.sidebar.refresh(n.cat)
            self.reveal(model.catalog_node(n.cat))

    # ------------------------------------------------------------------ open, new, save, close
    def on_open(self):
        dialogs.open_files(self, "Open catalog", "Gatalog catalogs (*.gatalog)", ("*.gatalog",), self._open_all)

    def _open_all(self, paths: list[str]):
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

    def ask_destination(self, cat: Cat, then):
        folder, name = model.save_suggestion(cat, [c.path for c in self.cats if c.saved])
        title = "Save a copy of the catalog" if cat.saved else "Save catalog"
        dialogs.save_file(self, title, folder, name, lambda chosen: self._chosen(chosen, then))

    def _chosen(self, chosen: str, then):
        try:
            dest = model.destination(chosen, [c.path for c in self.cats])
        except ValueError as e:
            self.error(e)
            return
        then(dest)

    def adopt(self, cat: Cat, dest: str):
        """The unsaved catalog now lives at `dest`: switch to it and drop the temporary file."""
        old = cat.path
        cat.db.close()
        cat.db = CatalogDB.open(dest)
        cat.path, cat.saved = dest, True
        delete_catalog_files(old)
        self.remember(dest)
        self.sidebar.relabel(cat)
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
        self.ask_destination(cat, lambda dest: self._save_to(cat, dest, adopt))

    def _save_to(self, cat: Cat, dest: str, adopt: bool):
        self.set_busy(True, f"Saving {os.path.basename(dest)}…")

        def finished(_res, exc):
            self.set_busy(False)
            if exc:
                self.error(f"Could not save: {exc}")
                return
            if adopt:
                self.adopt(cat, dest)
            self.status.set_label(f"Saved {dest}")
        self.run_async(lambda _cancel: write_copy(cat.path, dest), finished)

    def resolve_unsaved(self, cat: Cat, then):
        """Before closing: ask what to do with an unsaved catalog. `then` is not called if the user cancels."""
        if cat.saved:
            then()
            return
        dialogs.alert(self, f"Save “{cat.name}” before closing?",
                      "It has not been saved yet. If you discard it, it is gone.", ["Cancel", "Discard", "Save…"], 0,
                      lambda answer: self._unsaved_answered(cat, answer, then))

    def _unsaved_answered(self, cat: Cat, answer: int, then):
        if answer == 1:
            then()
        elif answer == 2:
            self.ask_destination(cat, lambda dest: self._save_now(cat, dest, then))

    def _save_now(self, cat: Cat, dest: str, then):
        try:
            write_copy(cat.path, dest)
        except Exception as e:  # noqa: BLE001
            self.error(f"Could not save: {e}")
            return
        self.adopt(cat, dest)
        then()

    def on_close_catalog(self):
        if self.node is not None:
            self.close_catalog(self.node.cat)

    def close_catalog(self, cat: Cat):
        self.resolve_unsaved(cat, lambda: self._drop(cat))

    def _drop(self, cat: Cat):
        """Take a catalog out of the window."""
        self.node = None
        self.back_stack.clear()
        self.fwd_stack.clear()
        self.content.show([], self.icon_px())     # nothing on screen may still read the closing database
        self.sidebar.remove(cat)
        cat.db.close()
        if not cat.saved:
            delete_catalog_files(cat.path)             # discarded
        self.cats.remove(cat)
        if cat.path in self.prefs.open_catalogs:
            self.prefs.open_catalogs.remove(cat.path)
            self.prefs.save()
        self.update_pathbar()
        if self.cats:
            self.reveal(model.catalog_node(self.cats[0]), push=False)
        self.update_ui()

    # ------------------------------------------------------------------ import
    def on_import(self):
        if not self.busy:
            dialogs.open_files(self, "Import WhereIsIt catalogs", "WhereIsIt catalogs (*.ctf, *.bak)",
                               ("*.ctf", "*.CTF", "*.bak", "*.BAK"), self.import_files)

    def import_files(self, paths: list[str]):
        """Convert each .ctf into a temporary catalog; Save decides where it goes."""
        jobs = [(p, new_unsaved_path(os.path.splitext(os.path.basename(p))[0])) for p in paths]
        codepage = self.prefs.codepage
        self.set_busy(True, "Importing…")

        def work(cancel):
            done = []
            sizes = [count_entries(src, codepage) for src, _ in jobs]
            total, before = max(sum(sizes), 1), 0
            for (src, out), size in zip(jobs, sizes):
                base = os.path.basename(src)

                def prog(msg, frac, before=before, size=size, base=base):
                    f = -1 if frac < 0 else (before + frac * size) / total
                    GLib.idle_add(self.set_progress, f"{base}: {msg}", f)
                import_ctf(src, out, codepage, prog, cancel)
                done.append(out)
                before += size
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
        entries = _source_entries(self.folder)
        ids = [sid for sid, _text in entries]
        keep = self._source_id if self._source_id in ids else ids[0]
        self.source.handler_block_by_func(self.on_source_changed)
        self.source_ids = ids
        self.source_list.splice(0, self.source_list.get_n_items(), [text for _sid, text in entries])
        self.source.handler_unblock_by_func(self.on_source_changed)
        self._select_source(None if keep == CHOOSE else keep)

    def _select_source(self, sid):
        self._source_id = sid
        self.source.handler_block_by_func(self.on_source_changed)
        self.source.set_selected(self.source_ids.index(sid))
        self.source.handler_unblock_by_func(self.on_source_changed)

    def on_source_changed(self, *_):
        sid = self.source_ids[self.source.get_selected()]
        if sid != CHOOSE:
            self._source_id = sid
            return
        self._select_source(self._source_id)     # "Choose folder…" is a command, not a source
        self.choose_folder(self.use_folder)

    def choose_folder(self, then):
        dialogs.select_folder(self, "Choose a folder to catalogue", then)

    def use_folder(self, path: str):
        self.folder = path
        self._source_id = FOLDER
        self.reload_drives()

    def on_active_changed(self, *_):
        if self.is_active() and not self.busy and self.stack.get_visible_child_name() == "browser":
            self.reload_drives()

    def target_catalog(self) -> Cat | None:
        return self.current_catalog() or self.on_new_catalog()

    def on_scan(self):
        if self.busy:
            return
        sid = self._source_id
        if sid and sid.startswith("dev:"):
            title = self.source_list.get_string(self.source_ids.index(sid))
            self.scan_source(device=sid[4:], title=title)
        elif sid == FOLDER:
            self.scan_source(path=self.folder)
        else:
            self.choose_folder(self._scan_chosen)

    def _scan_chosen(self, path: str):
        self.use_folder(path)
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
        default = label or os.path.basename((path or "").rstrip("/")) or "Disc"
        dialogs.ask_text(self, "Disc name", "Name of this disc in the catalog:", default, "Scan",
                         lambda name: self._start_scan(device, path, name, label))

    def _start_scan(self, device: str | None, path: str | None, name: str, label: str):
        cat = self.target_catalog()
        if cat is None:
            return
        selected = self.node.disc_id if self.node is not None and self.node.cat is cat else None
        old = model.matching_disc(cat, name, label, selected)
        if old is None:
            return self._run_scan(cat, device, path, name, label=label)
        detail = ("Update adds the files, folders and thumbnails that are missing. Nothing is removed.\n\n"
                  "Replace deletes the entry and scans it afresh: what is no longer there is dropped, and so are "
                  "image notes imported from WhereIsIt.")
        if not self.prefs.thumbnails:
            detail += "\n\nThumbnails are turned off in Preferences, so Replace leaves the disc without any."
        where = f" (group {old.grp})" if old.grp else ""
        choices = ({}, {"label": label}, {"update": old.id}, {"label": label, "replace": old.id})
        dialogs.alert(self, f"“{old.name}”{where} is already in {cat.name}", detail,
                      ["Cancel", "Add as new", "Update", "Replace"], 0,
                      lambda answer: answer and self._run_scan(cat, device, path, name, **choices[answer]))

    def _run_scan(self, cat: Cat, device: str | None, path: str | None, name: str, **how):
        options = dict(how, thumbnails=self.prefs.thumbnails, thumb_size=self.prefs.thumb_size,
                       progress=lambda m, f: GLib.idle_add(self.set_progress, m, f))
        self.set_busy(True, "Scanning…")

        def finished(disc_id, exc):
            self.set_busy(False)
            if exc:
                self.error(f"Scan failed: {exc}")
                return
            if "update" in how or "replace" in how:
                self._forget_history()              # it may point at entries that are gone or have changed
            self.sidebar.refresh(cat)
            self.reveal(model.disc_node(cat, cat.db.disc(disc_id)))
            if device:
                self.reload_drives()
        self.run_async(lambda cancel: _scan(cat.path, device, path, name, cancel, **options), finished)

    # ------------------------------------------------------------------ busy state, background work
    def set_progress(self, text: str, frac: float):
        if not self.busy:
            return False
        self.ready_hint.set_label(text)
        self.status.set_label(text)
        if frac < 0:
            self.progress.pulse()
            self.percent.set_label("")
        else:
            self.progress.set_fraction(min(1.0, frac))
            self.percent.set_label(f"{int(min(1.0, frac) * 100)}%")
        return False

    def set_busy(self, busy: bool, message: str = ""):
        self.busy = busy
        self.ready_box.set_sensitive(not busy)
        self.stop_btn.set_visible(busy)
        self.progress.set_visible(busy)
        self.percent.set_visible(busy)
        self.percent.set_label("")
        self.ready_hint.set_visible(busy)
        self.set_cursor_from_name("wait" if busy else None)
        self._update_actions()
        if busy:
            self.stop_btn.spinner.start()
            self.progress.set_fraction(0)
            self.ready_hint.set_label(message)
            self.status.set_label(message)
        else:
            self.stop_btn.spinner.stop()
            self.update_status()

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
    def _update_actions(self):
        has = bool(self.cats)
        for name in ("back", "forward", "up", "find", "properties", "close-catalog", "save-as"):
            self.actions[name].set_enabled(has)
        unsaved = self.node is not None and not self.node.cat.saved
        self.actions["save"].set_enabled(unsaved and not self.busy)
        self.actions["scan"].set_enabled(not self.busy)

    def update_ui(self):
        has = bool(self.cats)
        self.stack.set_visible_child_name("browser" if has else "ready")
        self.scan_btn.set_visible(has)
        if has:
            self.apply_view()
        else:
            self.refresh_recent()
        self._update_actions()

    def error(self, msg):
        dialogs.error(self, msg)

    def on_close_request(self, *_):
        unsaved = [c for c in self.cats if not c.saved]
        if unsaved and not self._quit_confirmed:
            self._confirm_quit(unsaved)
            return True                              # keep the window until every one is answered
        if self.cancel:
            self.cancel.set()
        self.content.show([], self.icon_px())
        for c in self.cats:
            c.db.close()
        return False

    def _confirm_quit(self, unsaved: list[Cat]):
        if unsaved:
            self.resolve_unsaved(unsaved[0], lambda: self._confirm_quit(unsaved[1:]))
        else:
            self._quit_confirmed = True
            GLib.idle_add(self.close)      # GTK ignores a close() made while it is still asking to close


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ICON,
                         flags=Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.NON_UNIQUE)

    def do_startup(self):
        Gtk.Application.do_startup(self)
        setup_display()

    def _window(self) -> Window:
        return self.props.active_window or Window(self)

    def do_activate(self):
        self._window().present()

    def do_open(self, files, n, hint):
        win = self._window()
        ctf = [f.get_path() for f in files if f.get_path().lower().endswith((".ctf", ".bak"))]
        for f in files:
            if f.get_path().lower().endswith(".gatalog"):
                win.open_catalog(f.get_path())
        win.present()
        if ctf:
            GLib.idle_add(lambda: (win.import_files(ctf), False)[1])


def main() -> int:
    return App().run(sys.argv)
