"""What the window shows, worked out from the catalog. No widgets here."""
from __future__ import annotations

import datetime
import os
import re
from dataclasses import dataclass

from gi.repository import GLib

from .db import CatalogDB, Disc, Entry

SEARCH_LIMIT = 300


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


@dataclass
class Row:
    """One line of the content view."""
    name: str
    size: str
    type: str
    modified: str
    details: str
    icon: str | None                # themed icon name; None: the icon of the file's type, by its name
    bytes: int                      # what the Size column sorts by


@dataclass
class Properties:
    rows: list
    info: str = ""
    thumb: bytes | None = None


def node_key(n: Node | None):
    return None if n is None else (n.kind, n.cat.path, n.disc_id, n.entry_id, n.group)


def human_size(n: int | None) -> str:
    return GLib.format_size(n or 0)


def format_time(ts: int | None, date_only: bool = False) -> str:
    """Catalog times are local wall-clock seconds (no zone), so format without converting."""
    if not ts:
        return ""
    dt = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=ts)
    return dt.strftime("%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M")


def thumbnail_turn(info: str, width: int, height: int) -> int:
    """Degrees to turn a width x height thumbnail clockwise to stand it upright, going by the image's note.

    WhereIsIt stores most thumbnails as the camera's sensor saw the picture, and writes the EXIF orientation in
    the note ("6000 x 4000, ..." then "Orientation: 90 deg Counter-Clockwise"). For a normal, landscape original
    the turn needed is the opposite of the one named; where the note gives a portrait size it is the one named.
    A thumbnail that is already portrait has been turned."""
    found = re.search(r"^Orientation: (90 deg Counter-Clockwise|90 deg Clockwise|Upsidedown)\s*$", info, re.M)
    if not found:
        return 0
    if found[1] == "Upsidedown":
        return 180
    if width <= height:
        return 0
    turn = 90 if found[1] == "90 deg Counter-Clockwise" else 270
    size = re.match(r"(\d+) x (\d+)", info)
    if size and int(size[1]) < int(size[2]):
        turn = 360 - turn
    return turn


# ------------------------------------------------------------------ the tree of nodes
def catalog_node(cat: Cat) -> Node:
    return Node("catalog", cat, name=cat.name)


def group_node(cat: Cat, group: str) -> Node:
    return Node("group", cat, group=group, name=group)


def disc_node(cat: Cat, disc: Disc) -> Node:
    return Node("disc", cat, disc.id, group=disc.grp, name=disc.name, disc=disc)


def entry_node(cat: Cat, entry: Entry, group: str | None, note: str = "") -> Node:
    return Node("dir" if entry.is_dir else "file", cat, entry.disc_id, entry.id, group, entry.name, entry, note=note)


def _top_nodes(cat: Cat) -> list[Node]:
    """Groups and ungrouped discs, in the database's order (ungrouped first, then by group)."""
    nodes: dict = {}
    for d in cat.db.discs():
        if d.grp:
            nodes.setdefault(("group", d.grp), group_node(cat, d.grp))
        else:
            nodes[("disc", d.id)] = disc_node(cat, d)
    return list(nodes.values())


def children_of(node: Node) -> list[Node]:
    cat = node.cat
    if node.kind == "catalog":
        return _top_nodes(cat)
    if node.kind == "group":
        return [disc_node(cat, d) for d in cat.db.discs() if d.grp == node.group]
    return [entry_node(cat, e, node.group) for e in cat.db.children(node.disc_id, node.entry_id)]


def _above_disc(n: Node) -> Node:
    return group_node(n.cat, n.group) if n.group else catalog_node(n.cat)


def _above_entry(n: Node) -> Node:
    e = n.entry
    if e.parent_id is None:
        return disc_node(n.cat, n.cat.db.disc(n.disc_id))
    return entry_node(n.cat, n.cat.db.entry(e.parent_id), n.group)


def parent_of(n: Node) -> Node | None:
    if n.kind == "catalog":
        return None
    if n.kind == "group":
        return catalog_node(n.cat)
    return _above_disc(n) if n.kind == "disc" else _above_entry(n)


def chain_of(n: Node | None) -> list[Node]:
    """The nodes from the catalog down to `n`, for the path bar."""
    chain: list[Node] = []
    while n is not None:
        chain.append(catalog_node(n.cat) if n.kind == "catalog" else n)     # it may have been renamed
        n = parent_of(n)
    return chain[::-1]


def search(cats: list[Cat], text: str, limit: int = SEARCH_LIMIT) -> tuple[list[Node], str]:
    """Matching entries of every catalog, and the status line that goes with them."""
    nodes = [entry_node(cat, e, cat.db.disc(e.disc_id).grp, note=f"{cat.name} / {disc_name}")
             for cat in cats for e, disc_name in cat.db.search(text, limit)]
    more = f" (first {limit} per catalog)" if len(nodes) >= limit else ""
    return nodes, f"{len(nodes)} matches{more}"


# ------------------------------------------------------------------ rows of the content view
def _group_row(n: Node) -> Row:
    members = [d for d in n.cat.db.discs() if d.grp == n.group]
    return Row(n.name, f"{len(members)} discs", "Group", "", "", "folder", 0)


def _disc_row(n: Node) -> Row:
    d = n.disc
    label = f" · {d.label}" if d.label and d.label != d.name else ""
    return Row(n.name, human_size(d.used_bytes), "Disc", format_time(d.scanned_at, True), f"{d.file_count} files{label}",
               "media-optical", d.used_bytes or 0)


def _dir_row(n: Node) -> Row:
    e = n.entry
    return Row(n.name, human_size(e.size), "Folder", format_time(e.mtime), n.note, "folder", e.size)


def _type_of(e: Entry) -> str:
    return e.ext.upper() + " file" if e.ext else "File"


def _file_row(n: Node) -> Row:
    e = n.entry
    first_line = e.info.splitlines()[0] if e.info else ""
    return Row(n.name, human_size(e.size), _type_of(e), format_time(e.mtime), n.note or first_line, None, e.size)


_ROWS = {"group": _group_row, "disc": _disc_row, "dir": _dir_row, "file": _file_row}


def row_of(n: Node) -> Row:
    return _ROWS[n.kind](n)


# ------------------------------------------------------------------ status line
def _selection_text(selected: list[Node]) -> str:
    files = [s for s in selected if s.kind == "file"]
    size = f" ({human_size(sum(s.entry.size for s in files))})" if files else ""
    return f"{len(selected)} selected{size}"


def status_text(node: Node | None, selected: list[Node], shown: int) -> str:
    if selected:
        return _selection_text(selected)
    if node is None:
        return ""
    if node.kind == "catalog":
        d, f, s = node.cat.db.totals()
        return f"{d} discs, {f:,} files, {human_size(s)} in {node.cat.name}"
    if node.kind == "group":
        return f"{shown} items"
    folders, files, size = node.cat.db.folder_summary(node.disc_id, node.entry_id)
    return f"{folders} folders, {files} files ({human_size(size)})"


# ------------------------------------------------------------------ properties
def _catalog_properties(n: Node) -> Properties:
    db = n.cat.db
    d, f, s = db.totals()
    return Properties([("Name", n.cat.name), ("File", n.cat.path), ("Discs", str(d)), ("Files", f"{f:,}"),
                       ("Used on discs", human_size(s)),
                       ("Source", db.get_meta("source_file") or db.get_meta("source", "created here")),
                       ("Owner", db.get_meta("user"))])


def _group_properties(n: Node) -> Properties:
    ds = [d for d in n.cat.db.discs() if d.grp == n.group]
    return Properties([("Group", n.group or ""), ("Discs", str(len(ds))),
                       ("Files", f"{sum(d.file_count for d in ds):,}"),
                       ("Used", human_size(sum(d.used_bytes or 0 for d in ds)))])


def _disc_properties(n: Node) -> Properties:
    d = n.cat.db.disc(n.disc_id)
    source = "imported from WhereIsIt" if d.source == "ctf" else f"scanned from {d.source_path}"
    return Properties([("Name", d.name), ("Volume label", d.label), ("File system", d.fs),
                       ("Scanned", format_time(d.scanned_at)), ("Used", human_size(d.used_bytes)),
                       ("Files", f"{d.file_count:,}"), ("Folders", f"{d.folder_count:,}"), ("Group", d.grp or ""),
                       ("Audio CD id", d.cd_id), ("Location", d.location), ("Source", source)], info=d.comment)


def _entry_properties(n: Node) -> Properties:
    db = n.cat.db
    e = n.entry
    disc = db.disc(e.disc_id)
    path = "/".join(p.name for p in db.path_of(e.id))
    rows = [("Name", e.name), ("Where", f"{disc.name} / {path}" if "/" in path else disc.name),
            ("Type", "Folder" if e.is_dir else _type_of(e)),
            ("Size", f"{human_size(e.size)} ({e.size:,} bytes)"), ("Modified", format_time(e.mtime))]
    thumb = db.thumbnail(e.disc_id, e.id) if e.has_thumb else None
    return Properties(rows, info=e.info, thumb=thumb)


_PROPERTIES = {"catalog": _catalog_properties, "group": _group_properties, "disc": _disc_properties,
               "dir": _entry_properties, "file": _entry_properties}


def properties(n: Node) -> Properties:
    """The non-empty name/value pairs about `n`, its text note and its thumbnail."""
    found = _PROPERTIES[n.kind](n)
    found.rows = [(k, v) for k, v in found.rows if v]
    return found


# ------------------------------------------------------------------ scanning
def matching_disc(cat: Cat, name: str, label: str = "", selected: int | None = None) -> Disc | None:
    """The disc of `cat` that a scan with this name (or volume label, for a drive) is probably a new reading of.
    Of several, the selected one."""
    discs = cat.db.discs()
    found = ([d for d in discs if d.name.casefold() == name.casefold()]
             # older scans stored the label with "_" for each space
             or [d for d in discs if label and d.label in (label, label.replace(" ", "_"))])
    return next((d for d in found if d.id == selected), found[0] if found else None)


# ------------------------------------------------------------------ saving
def save_suggestion(cat: Cat, saved_paths: list[str]) -> tuple[str, str]:
    """(folder, file name) the save dialog starts with."""
    if cat.source_dir and os.path.isdir(cat.source_dir):
        folder = cat.source_dir
    else:
        folder = os.path.dirname(saved_paths[0]) if saved_paths else os.path.expanduser("~")
    return folder, cat.name + (" copy.gatalog" if cat.saved else ".gatalog")


def destination(chosen: str, open_paths: list[str]) -> str:
    """The file to save to; ValueError when it is one of the open catalogs."""
    dest = chosen if chosen.endswith(".gatalog") else chosen + ".gatalog"
    if os.path.abspath(dest) in open_paths:
        raise ValueError("That file is an open catalog. Choose another file.")
    return dest
