"""Thumbnails of the pictures in a folder or on a disc.

A scan is limited by the disc, then by decoding. Cameras store a small preview in the header of each JPEG, so
where that preview will do, only the start of the file is read and only the preview is decoded. Phones do the
same in HEIC files."""
from __future__ import annotations

import os
import struct
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator

from . import heif
from .ctf import jpeg_size

HEAD = 128 * 1024       # what is read of a file first; an EXIF header is at most 64 KB
MAX_CUT = 0.2           # the most of a preview that is cut off to give it the shape of the photo
WORKERS = min(8, os.cpu_count() or 1)
# GdkPixbuf has glycin's sandboxed loader decode whole HEIC and AVIF pictures. With glycin 2.1 several at once can
# freeze for good, so they take turns.
_ONE_AT_A_TIME = threading.Lock()

Thumbnail = tuple[bytes, int, int]      # WebP, width, height


@dataclass
class Picture:
    """What to make a thumbnail of: a whole file, or the preview taken from its header."""
    data: bytes
    orientation: int | None = None      # EXIF orientation of a preview; None: `data` says it itself
    shape: float | None = None          # width / height of the photo a preview stands for
    heif: bool = False                  # `data` is the start of a HEIC file; its preview is to be decoded

    @property
    def partial(self) -> bool:
        """A preview: if it turns out not to decode, the whole file is still there to try."""
        return self.heif or self.orientation is not None


def image_extensions() -> set[str]:
    """Extensions of the pictures GdkPixbuf can read here. It depends on the loaders installed (HEIC needs
    heif-gdk-pixbuf, for one)."""
    try:
        import gi
        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf
    except (ImportError, ValueError):       # no GdkPixbuf: make_thumbnail makes none either
        return set()
    return {ext.lower() for fmt in GdkPixbuf.Pixbuf.get_formats() for ext in fmt.get_extensions()}


# ------------------------------------------------------------------------------------------- the EXIF header
def _exif(head: bytes) -> bytes | None:
    """The TIFF block of a JPEG's EXIF segment."""
    i = 2
    while head[:2] == b'\xff\xd8' and i + 4 <= len(head) and head[i] == 0xFF:
        length = struct.unpack_from('>H', head, i + 2)[0]
        if head[i + 1] == 0xE1 and head[i + 4:i + 10] == b'Exif\0\0':
            return head[i + 10:i + 2 + length]
        i += 2 + length
    return None


def _directory(tiff: bytes, order: str, offset: int) -> tuple[dict[int, int], int]:
    """The numbers of one TIFF directory by tag, and where the next directory is (0: there is none)."""
    count = struct.unpack_from(order + 'H', tiff, offset)[0]
    values = {}
    for at in range(offset + 2, offset + 2 + 12 * count, 12):
        tag, kind = struct.unpack_from(order + 'HH', tiff, at)
        values[tag] = struct.unpack_from(order + ('H' if kind == 3 else 'I'), tiff, at + 8)[0]
    return values, struct.unpack_from(order + 'I', tiff, offset + 2 + 12 * count)[0]


def _shape(head: bytes, tiff: bytes, order: str, main: dict[int, int]) -> float | None:
    """Width / height of the photo: from its frame header, or from what EXIF records if that comes too late."""
    size = jpeg_size(head)
    if size is None and 0x8769 in main:                         # the Exif sub-directory
        sub = _directory(tiff, order, main[0x8769])[0]
        size = sub.get(0xA002, 0), sub.get(0xA003, 0)
    return size[0] / size[1] if size and all(size) else None


def _fits(preview: bytes, size: int, shape: float | None) -> bool:
    """Whether the preview is large enough, and about the shape of the photo."""
    own = jpeg_size(preview) if preview[:2] == b'\xff\xd8' else None
    return own is not None and _shaped(own, size, shape)


def _shaped(own: tuple[int, int], size: int, shape: float | None) -> bool:
    if max(own) < size or not all(own):
        return False
    if shape is None:
        return True
    ratio = own[0] / own[1] / shape
    return min(ratio, 1 / ratio) >= 1 - MAX_CUT                 # a sideways preview is far off


def exif_preview(head: bytes, size: int) -> Picture | None:
    """The preview in the header of a JPEG, if it will do for a thumbnail of `size`."""
    try:
        tiff = _exif(head)
        if tiff is None:
            return None
        order = '<' if tiff[:2] == b'II' else '>'
        main, following = _directory(tiff, order, struct.unpack_from(order + 'I', tiff, 4)[0])
        second = _directory(tiff, order, following)[0] if following else {}
        preview = tiff[second.get(0x201, 0):second.get(0x201, 0) + second.get(0x202, 0)]
        shape = _shape(head, tiff, order, main)
        return Picture(preview, main.get(0x112, 1), shape) if _fits(preview, size, shape) else None
    except (struct.error, IndexError):                          # a damaged header: read the whole file
        return None


def heif_preview(head: bytes, size: int) -> Picture | None:
    sizes = heif.preview_sizes(head)
    if sizes is None:
        return None
    own, (width, height) = sizes
    shape = width / height
    return Picture(head, shape=shape, heif=True) if _shaped(own, size, shape) else None


def read_picture(path: str, size: int) -> Picture:
    with open(path, 'rb') as f:
        head = f.read(HEAD)
        return exif_preview(head, size) or heif_preview(head, size) or Picture(head + f.read())


# -------------------------------------------------------------------------------------------------- making
def _cut(pb, shape: float):
    """The middle of `pb` that has the given shape: this takes off the black bars around a preview."""
    w, h = pb.get_width(), pb.get_height()
    cw, ch = min(w, int(h * shape)), min(h, int(w / shape))      # rounded down: no line of a bar stays
    return pb.new_subpixbuf((w - cw) // 2, (h - ch) // 2, cw, ch).copy()


def _decode(picture: Picture, size: int):
    """A pixbuf that fits in `size` x `size`."""
    from gi.repository import GdkPixbuf, Gio, GLib
    if not picture.heif:
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(picture.data))
        with _ONE_AT_A_TIME if picture.data[4:8] == b'ftyp' else nullcontext():
            return GdkPixbuf.Pixbuf.new_from_stream_at_scale(stream, size, size, True, None)
    pixels, w, h, stride = heif.preview_pixels(picture.data)
    pb = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(pixels), GdkPixbuf.Colorspace.RGB, False, 8, w, h, stride)
    scale = size / max(w, h)
    return pb.scale_simple(max(1, round(w * scale)), max(1, round(h * scale)), GdkPixbuf.InterpType.BILINEAR)


def make_thumbnail(picture: Picture, size: int = 160, quality: int = 70) -> Thumbnail | None:
    """WebP thumbnail via GdkPixbuf (decodes at reduced size where the format allows)."""
    try:
        import gi
        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf
        pb = _decode(picture, size)
        if picture.shape:
            pb = _cut(pb, picture.shape)
        if picture.orientation:
            pb.set_option('orientation', str(picture.orientation))
        pb = pb.apply_embedded_orientation()         # cameras store portraits sideways, with an EXIF tag
        if pb.get_has_alpha():
            pb = pb.composite_color_simple(pb.get_width(), pb.get_height(), GdkPixbuf.InterpType.BILINEAR,
                                           255, 8, 0xFFFFFF, 0xFFFFFF)
        ok, data = pb.save_to_bufferv('webp', ['quality'], [str(quality)])
        return (bytes(data), pb.get_width(), pb.get_height()) if ok else None
    except Exception:       # noqa: BLE001 - unreadable or unsupported image: no thumbnail
        return None


def _start(pool: ThreadPoolExecutor, path: str, size: int) -> tuple:
    """Read a file and set a worker on it: (whether only a preview was taken, the future thumbnail)."""
    try:
        picture = read_picture(path, size)
    except OSError:
        return False, pool.submit(lambda: None)
    return picture.partial, pool.submit(make_thumbnail, picture, size)


def _finish(key, path: str, partial: bool, future, size: int) -> tuple:
    made = future.result()
    if made is None and partial:                # read here, so that still only one thread reads
        try:
            with open(path, 'rb') as f:
                made = make_thumbnail(Picture(f.read()), size)
        except OSError:
            pass
    return key, made


def thumbnails(jobs: Iterable[tuple], size: int, check: Callable[[], None]) -> Iterator[tuple]:
    """(key, thumbnail or None) for each (key, path), in the order given.

    The calling thread alone reads, one file after another, so a disc is never asked to seek between two files
    at once. Other threads decode. `check` is called before each file and may raise to stop."""
    with ThreadPoolExecutor(WORKERS) as pool:
        waiting: deque = deque()                # at most two for each worker, to bound memory
        for key, path in jobs:
            check()
            waiting.append((key, path, *_start(pool, path, size)))
            while len(waiting) > 2 * WORKERS:
                yield _finish(*waiting.popleft(), size)
        while waiting:
            yield _finish(*waiting.popleft(), size)
