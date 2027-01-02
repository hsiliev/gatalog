"""Thumbnails: from the preview a camera stores in a JPEG where it will do, else from the whole file."""
import os
import struct
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, '..')]
import gi  # noqa: E402
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf, GLib  # noqa: E402

import heif_sample  # noqa: E402
from gatalog import thumbs  # noqa: E402

RED, BLUE = 0xFF0000FF, 0x0000FFFF


def jpeg(w, h, colour, bars=0):
    """A one-colour JPEG, with `bars` rows of black above and below."""
    pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, w, h)
    pb.fill(0x000000FF if bars else colour)
    if bars:
        pb.new_subpixbuf(0, bars, w, h - 2 * bars).fill(colour)
    return bytes(pb.save_to_bufferv("jpeg", [], [])[1])


def photo(main, preview, orientation=1):
    """`main` with `preview` stored in its EXIF header, the way cameras do it."""
    ifd0 = struct.pack("<HHHIHHI", 1, 0x112, 3, 1, orientation, 0, 26)             # then IFD1 at 26
    ifd1 = struct.pack("<HHHIIHHIII", 2, 0x201, 4, 1, 56, 0x202, 4, 1, len(preview), 0)
    tiff = b"II*\0" + struct.pack("<I", 8) + ifd0 + ifd1 + preview
    app1 = b"Exif\0\0" + tiff
    return main[:2] + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + main[2:]


def saved(data, name="a.jpg"):
    path = os.path.join(tempfile.mkdtemp(), name)
    with open(path, "wb") as f:
        f.write(data)
    return path


def made(data, size=160):
    """(colour, width, height) of the thumbnail of a file holding `data`."""
    return made_of(saved(data), size)


def made_of(path, size=160):
    webp, w, h = thumbs.make_thumbnail(thumbs.read_picture(path, size), size)
    loader = GdkPixbuf.PixbufLoader()
    loader.write_bytes(GLib.Bytes.new(webp))
    loader.close()
    pb = loader.get_pixbuf()
    pixels, colour = pb.get_pixels(), None
    r, _g, b = pixels[0], pixels[1], pixels[2]                  # the corner shows any black bar left
    colour = "red" if r > 200 and b < 60 else "blue" if b > 200 and r < 60 else "black"
    assert (pb.get_width(), pb.get_height()) == (w, h)
    return colour, w, h


def test_the_camera_preview_is_used_and_its_black_bars_are_cut_off():
    assert made(photo(jpeg(600, 400, RED), jpeg(160, 120, BLUE, bars=7))) == ("blue", 160, 106)


def test_the_preview_is_turned_as_the_photo_says():
    assert made(photo(jpeg(600, 450, RED), jpeg(320, 240, BLUE), orientation=6)) == ("blue", 120, 160)


def test_the_whole_photo_is_read_when_the_preview_will_not_do():
    main = jpeg(600, 450, RED)
    assert made(photo(main, jpeg(160, 120, BLUE)), size=320) == ("red", 320, 240)       # too small
    assert made(photo(main, jpeg(240, 320, BLUE))) == ("red", 160, 120)                 # turned differently
    assert made(photo(jpeg(900, 300, RED), jpeg(320, 240, BLUE))) == ("red", 160, 53)   # too much to cut off
    assert made(main) == ("red", 160, 120)                                              # none
    assert made(photo(main, b"not a picture")) == ("red", 160, 120)


def test_a_damaged_header_and_other_formats_are_read_whole():
    main = jpeg(600, 450, RED)
    damaged = main[:2] + b"\xff\xe1\x00\x10Exif\0\0II*\0\xff\xff\xff\x7f" + main[2:]
    assert made(damaged) == ("red", 160, 120)
    png = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    png.fill(BLUE)
    assert made(bytes(png.save_to_bufferv("png", [], [])[1])) == ("blue", 160, 100)


def test_the_preview_in_a_heic_kind_of_file_is_used_where_it_is_large_enough():
    path = os.path.join(tempfile.mkdtemp(), "a.avif")
    if not heif_sample.write(path):
        print("skipped: no AVIF encoder")
        return
    assert made_of(path) == ("blue", 160, 120)                  # the preview, 320 x 240
    if "avif" in thumbs.image_extensions():                     # reading the picture itself needs the loader
        assert made_of(path, size=400) == ("red", 400, 300)     # the preview is too small
        heif_sample.write(path, box=0)
        assert made_of(path) == ("red", 160, 120)               # no preview


def test_many_files_come_back_in_the_order_given():
    good = saved(jpeg(320, 240, RED))
    paths = [good, saved(b"junk"), "/nowhere/at/all.jpg"] + [good] * 40
    results = list(thumbs.thumbnails(enumerate(paths), 160, lambda: None))
    assert [key for key, _ in results] == list(range(43))
    assert [t and t[1:] for _, t in results] == [(160, 120), None, None] + [(160, 120)] * 40


def test_a_preview_that_cannot_be_decoded_gives_way_to_the_whole_photo():
    broken = jpeg(320, 240, BLUE)
    broken = broken[:broken.index(b"\xff\xc0") + 19]          # its header, which tells the size, and no more
    path = saved(photo(jpeg(600, 450, RED), broken))
    assert thumbs.read_picture(path, 160).partial
    assert [t and t[1:] for _, t in thumbs.thumbnails([(0, path)], 160, lambda: None)] == [(160, 120)]


def test_whole_heic_kind_files_are_decoded_one_at_a_time():
    """The system's loader for them (glycin 2.1) can freeze when asked for several at once."""
    real = GdkPixbuf.Pixbuf.new_from_stream_at_scale
    running, most = [], []

    def slow(*arguments):
        running.append(1)
        most.append(len(running))
        time.sleep(0.02)
        running.pop()
        raise ValueError("no picture needed")
    GdkPixbuf.Pixbuf.new_from_stream_at_scale = slow
    try:
        path = saved(b"\0\0\0\x18ftypheic" + bytes(64), "a.heic")
        list(thumbs.thumbnails(enumerate([path] * 8), 160, lambda: None))
    finally:
        GdkPixbuf.Pixbuf.new_from_stream_at_scale = real
    assert len(most) == 8 and max(most) == 1


def test_stopping_reads_no_further():
    class Stop(Exception):
        pass
    read = []

    def check():
        if len(read) == 3:
            raise Stop

    def jobs():
        for i in range(100):
            read.append(i)
            yield i, "/nowhere.jpg"
    try:
        list(thumbs.thumbnails(jobs(), 160, check))
    except Stop:
        assert len(read) == 3
    else:
        raise AssertionError("ran to the end")


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("OK")
