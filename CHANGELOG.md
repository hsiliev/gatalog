# Changelog

What changed for users in each release. The release workflow publishes a version's section as its release notes.

## Unreleased

## 0.3.2 - 2027-01-02

### Changed
- Scanning is much faster: the small preview stored in JPEG and HEIC photos is used where it is large enough, one
  thread reads the disc in the order it was written, and several make the thumbnails.
- The progress bar fills from 0 to 100% with the percentage beside it, both when scanning and when importing.

### Fixed
- Disc labels keep their spaces; they were shown with underscores.

## 0.3.1 - 2027-01-01

### Added
- Rescan a disc that is already in the catalog, updating or replacing it.

### Changed
- Names are listed in natural order (2 before 10).

### Fixed
- Thumbnails of photos taken sideways are shown upright.

## 0.3.0 - 2026-12-25

### Changed
- The app now uses GTK 4.
- Shorter menu labels.

## 0.2.7 - 2026-12-23

First release.

### Added
- Import WhereIsIt `.ctf` catalogs, and scan folders and discs, into a single-file catalog.
- Browse with icon and list views, zoom, search, and a button that opens a search result's folder.
- Save, Save a copy, Rename catalog and Preferences.
- `.deb` package, with `.ctf` and `.gatalog` files opening in Gatalog.
