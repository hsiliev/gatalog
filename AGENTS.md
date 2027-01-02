# AGENTS.md

Guidance for an AI coding agent continuing this project.

## What this project is
The goal is an app that **imports WhereIsIt catalog files (`.ctf`, "Catalog 3.00")** into the app's
**own storage format** (single-file SQLite; see "Own storage format" below). The user does **not** need to write `.ctf`
files. The importer is **done and validated** (35 real catalogs parse with no mismatch). The app is
**Python 3 + GTK 4** (4.12 or newer, no libadwaita) for Linux Mint Cinnamon, laid out like the user's sibling project `../gInlay`.

## Layout
- `sample/` was **deleted by the user's request** (it held their catalogs). Tests that use
  `sample/` (`tests/test_ctf.py`, `tests/test_import.py`) need catalogs to be copied back in or passed as arguments.
- `gatalog/`: the app (`ctf.py` reader, `db.py` SQLite store, `importer.py` (import and scan), `thumbs.py` and
  `heif.py` (scan thumbnails); the UI is `app.py` (window), `sidebar.py`, `content.py`,
  `dialogs.py`, `widgets.py`, and `model.py`, which works out what they show and has no widgets). `main.py` starts it.
  `packaging/build-deb.sh` builds the .deb.
- `main.py`: the entry point (`./main.py [catalog.gatalog | file.CTF ...]`). `tests/`: plain scripts, run each with
  `PYTHONPATH=. /usr/bin/python3 tests/test_x.py` (`test_app.py` and `test_dialogs.py` need a display, see README); `.github/workflows/` runs them and builds the .deb on release.

## Ground rules
- **Do not modify `sample/`.**
- Do not change system settings or install packages without asking. Ask the user to run sudo commands themselves
  (`! sudo ...`).
- Use `python3 -I` for scripts that read untrusted files.

## Own storage format (design discussed with the user)
Decided with the user:
- **SQLite, one single file** (e.g. `*.gatalog`). Not a folder, not nested DBs or a ZIP of DBs
  (SQLite can't open a DB stored inside a BLOB or ZIP in place).
- **One shared catalog** (`disc`, `entry`) plus **per-disc thumbnail tables** `thumb_<discid>`
  inside the same file. A per-disc table makes drop and re-scan cheap and atomic (build
  `thumb_N_new`, swap in one transaction).
- Disc ids are app-generated integers, so formatting them into table names is fine; still cast
  with `int()` at the one place that builds the name.

Workload (from the user): 100-200 Blu-ray data discs of 25-100 GB, mostly **images**. Estimate:
1-4 million entries total (roughly 0.15-0.6 GB plus search index). Thumbnails dominate: 160 px WebP
is about 6-8 KB each, so tens of GB if every image gets one. **Open question for the user:** a
thumbnail for every image, or only a few per disc? Check what the `.ctf` samples actually store
before generating anything (reuse WhereIsIt's thumbnails if they are usable).

Draft schema (a guess until the `.ctf` fields are known; adjust to what the format holds):
```sql
PRAGMA application_id = 0x47414C47;   -- "GALG"
PRAGMA user_version   = 1;
PRAGMA auto_vacuum    = INCREMENTAL;  -- must be set before the first table is created
PRAGMA journal_mode   = WAL;

CREATE TABLE disc (
  id INTEGER PRIMARY KEY, label TEXT, title TEXT, volume_serial TEXT,
  media_type TEXT,                    -- BD-25 / BD-50 / BD-100
  capacity INTEGER, used INTEGER, shelf_location TEXT, notes TEXT,
  scanned_at INTEGER, thumb_schema INTEGER NOT NULL DEFAULT 1, cover_entry_id INTEGER);

CREATE TABLE entry (
  id INTEGER PRIMARY KEY,
  disc_id INTEGER NOT NULL REFERENCES disc(id) ON DELETE CASCADE,
  parent_id INTEGER,                  -- NULL for disc root
  name TEXT NOT NULL, is_dir INTEGER NOT NULL,
  size INTEGER, mtime INTEGER, ext TEXT, width INTEGER, height INTEGER);
CREATE INDEX entry_browse ON entry(disc_id, parent_id, name);
CREATE INDEX entry_ext    ON entry(ext);
CREATE VIRTUAL TABLE entry_fts USING fts5(name, content='entry', content_rowid='id');

-- per disc, created at import (N is an integer disc id):
CREATE TABLE thumb_N (
  entry_id INTEGER PRIMARY KEY,       -- = entry.id
  mime TEXT, w INTEGER, h INTEGER, hash BLOB, data BLOB NOT NULL) WITHOUT ROWID;

CREATE TABLE thumb_index (hash BLOB, disc_id INTEGER, entry_id INTEGER);  -- duplicate detection
CREATE INDEX thumb_index_hash ON thumb_index(hash);
```
Operations: import = one transaction for `disc` and `entry` rows, then create and fill `thumb_N`.
Remove disc = `DELETE FROM disc` (cascades), `DROP TABLE thumb_N`, delete its `thumb_index` rows,
`PRAGMA incremental_vacuum`. Keep thumbnail BLOBs out of `SELECT *` on `entry`. Back up with
`VACUUM INTO` or the SQLite backup API, not `cp`, while the app is running. Add a JSON export as a
secondary format. Not yet verified: FTS5 and `WITHOUT ROWID` performance at ~4M rows; benchmark on
generated data before committing. Do not hash file contents (reading 100 GB per disc is not worth it).

## How a scan processes data
The disc is the limit, then decoding. Measured on a UDF disc of phone and camera photos.

- The folder is listed first; the pictures are read afterwards, all together, sorted by inode. That stands for
  disc order: UDF gives no unprivileged way to ask where a file's data is.
- **One thread reads** (`thumbs.thumbnails`), so the drive never seeks between two files at once; up to 8 threads decode.
- **Stored previews first.** Only the first 128 KB of a file is read when it holds a preview at least as large as the
  thumbnail: the EXIF JPEG in a JPEG (32-36 ms a file against 174-310 ms whole), or the HEIC/AVIF preview, decoded
  through libheif (`heif.py`). Otherwise, or if the preview does not decode, the whole file is read.
- Camera previews can have black bars (cut off) or be turned differently from the photo (whole file is read).
- **Whole HEIC/AVIF pictures are decoded one at a time.** GdkPixbuf hands them to glycin, and glycin 2.1.5 froze
  for good with several at once. Do not remove that lock without rerunning many such files in parallel.
  JPEG, PNG and TIFF decoded in parallel without freezing.
- Progress: "Counting files" while listing, then the share of pictures done. `.ctf` import: share of entries written.

## Changelog
Every release has a section in `CHANGELOG.md`, written for users. Add a line under "Unreleased" with each change
they would notice; before tagging, rename it to `## X.Y.Z - date`. The release workflow fails without that section.

## Running the UI tests
Run `tests/test_app.py`, `tests/test_dialogs.py` and any trial launch of the app **headless**: windows on the
real desktop obstruct the user's work. Start `gtk4-broadwayd :7` in the background, run with
`GDK_BACKEND=broadway BROADWAY_DISPLAY=:7`, then stop that `gtk4-broadwayd`. (`xvfb-run` works too where installed.)
CI runs the tests in the C locale, which orders text differently from a desktop locale. Run them with
`LC_ALL=C` as well before pushing.

## How to write code here
Prefer `/ub-mode` when writing or changing code.
Its tools are in `~/workspace`: `crapper/crapper`, `dryer/dryer` and `mutator/mutator` (see each README).
