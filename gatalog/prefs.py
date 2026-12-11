"""Application preferences, stored as JSON in the user's config folder."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields


def config_path() -> str:
    base = os.environ.get("GATALOG_CONFIG") or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "gatalog")
    return os.path.join(base, "preferences.json")


@dataclass
class Prefs:
    thumbnails: bool = True                 # make a thumbnail for every image when scanning
    thumb_size: int = 160                   # longest side in pixels
    codepage: str = "cp1251"                # text encoding of imported WhereIsIt catalogs
    zoom: int = 64                          # icon size in the icon view, pixels
    list_view: bool = False                 # icon view (False) or list view
    open_catalogs: list = field(default_factory=list)   # catalog files to reopen at start
    recent: list = field(default_factory=list)          # recently opened catalog files, newest first

    @classmethod
    def load(cls) -> "Prefs":
        try:
            with open(config_path(), encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        base = cls()
        return cls(**{k: v for k, v in raw.items() if k in known and isinstance(v, type(getattr(base, k)))})

    def save(self) -> None:
        path = config_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(asdict(self), fh, indent=2, ensure_ascii=False)
        except OSError:
            pass
