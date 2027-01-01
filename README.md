# Gatalog

Offline catalog of your CDs, DVDs and Blu-rays for Linux (GTK 4). Scan a disc or folder once, then
browse and search what is on every disc without inserting it. Imports [WhereIsIt](https://www.whereisit-soft.com/)
(`.ctf`) catalogs, including their thumbnails.
Gatalog is an independent project, not affiliated with or endorsed by the makers of WhereIsIt.

> **Vibe-coded:** this app was built almost entirely by prompting an AI coding assistant (Claude Code), with a
> human steering and testing, not hand-written line by line. Expect rough edges, and review the code before
> relying on it.

![Gatalog browsing a scanned disc, with sample data](docs/screenshot.png)

## Install

A Debian/Ubuntu package (`.deb`) is attached to every
[release](https://github.com/hsiliev/gatalog/releases). Download it and install with:

    sudo apt install ./gatalog_<version>_all.deb

It pulls in the GTK dependencies and adds `gatalog` to the command line and the app menu.
Build it yourself with `packaging/build-deb.sh <version>`.

## Run from source

    ./main.py [catalog.gatalog | catalog.ctf ...]

Needs GTK 4.12 or newer and the system packages `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-gdkpixbuf-2.0`, `webp-pixbuf-loader` (the project
`.venv` cannot see them unless created with `--system-site-packages`).
Scans make thumbnails of every image format GdkPixbuf can read; HEIC and AVIF need `heif-gdk-pixbuf`.

## How it works

Gatalog opens on a start screen with the ways to begin (once a catalog is open they are in the hamburger menu): **New catalog**, **Open catalog**, **Import WhereIsIt
catalog**, and a list of recently opened catalogs. Once a catalog is open, **Scan** appears in the header bar: pick an
optical drive (or *Choose folder…*) in the selector at the bottom of the sidebar and press Scan. You name the disc, and
its folders, files and thumbnails of images are added to the catalog. Scanning a disc that is already listed (same
name, or same volume label) asks whether to **update** it (add only what is missing), **replace** it, or add it as new. **Preferences** (hamburger menu, Ctrl+,) holds whether to make
thumbnails, their size, and the text encoding used for imported catalogs.

Once a catalog is open the window is a file browser. The left side is a tree of the open catalogs: each catalog
holds its discs (grouped if the catalog had groups), and each disc its folders. The right side shows the
selected folder as icons (with thumbnails) or as a list.

- **New** and **imported** catalogs are kept in a temporary file, marked “(unsaved)”, until you press **Save**
  (the arrow button, Ctrl+S), which asks where to put the file. Closing an unsaved catalog asks whether to save it.
  **Save…** (hamburger menu, Ctrl+Shift+S) writes a backup copy of a catalog that is already saved. Changes to a saved catalog are
  stored in its file as you make them.
- **Catalogs** are single files (`*.gatalog`, SQLite). *New…*, *Open…* and *Close* are in the
  menu; several catalogs can be open at once.
- **Import from WhereIsIt…** (in the menu) converts `.ctf` (and `.bak`) files. Pick one or more, then the folder to save the
  new `.gatalog` files in. WhereIsIt's own thumbnails are kept. The `.ctf` is only read, never changed.
- **Search** (Ctrl+F) finds files and folders by any part of their name across all open catalogs.
- **Properties** (right click, or Alt+Enter) shows a disc's label, file system, scan date, size and file count, and
  a file's size, date, text notes (image size, tags) and thumbnail.
- *Remove disc from catalog…* deletes only the catalog entry, never anything on a disc.

Keys: Ctrl+R scan, Ctrl+N new, Ctrl+O open, Ctrl+I import, Ctrl+S save, Ctrl+Shift+S save a copy, Ctrl+F search, Alt+Left/Right/Up navigate, F5 look for drives.

## Notes

- Text in WhereIsIt catalogs has no stored encoding; Windows-1251 is assumed by default (change it in the
  settings before importing if names look wrong).
- Catalogs written with WhereIsIt's per-byte cipher option are not supported (none were available to test).
- Audio CDs cannot be scanned (only imported); a scanned disc is read through its mounted file system.

## Development checks

    PYTHONPATH=. /usr/bin/python3 tests/test_db.py            # store and folder scan
    PYTHONPATH=. /usr/bin/python3 tests/test_model.py         # what the window shows, without widgets
    PYTHONPATH=. xvfb-run -a /usr/bin/python3 tests/test_app.py      # the window (also test_dialogs.py)
    PYTHONPATH=. /usr/bin/python3 tests/test_ctf.py a.CTF ... # reader check on real catalogs
    PYTHONPATH=. /usr/bin/python3 tests/test_import.py a.CTF  # import and count

The last two need a display. Without `xvfb-run`, use GTK's own headless one: start `gtk4-broadwayd :7` and set
`GDK_BACKEND=broadway BROADWAY_DISPLAY=:7`.

## License

Apache License 2.0, see [LICENSE](LICENSE).
