"""The preview stored in a HEIC (or AVIF) picture, through libheif. GdkPixbuf gives only the picture itself.

Only the start of a file is needed: what describes the pictures, and the preview, come first."""
from __future__ import annotations

import ctypes as C
from contextlib import contextmanager
from functools import cache

RGB, INTERLEAVED = 1, 10        # libheif's colour space and channel layout for 8-bit RGB


class Error(C.Structure):
    _fields_ = [('code', C.c_int), ('subcode', C.c_int), ('message', C.c_char_p)]


P, OUT = C.c_void_p, C.POINTER(C.c_void_p)
_SIGNATURES = {
    'context_alloc': (P,),
    'context_free': (None, P),
    'context_read_from_memory_without_copy': (Error, P, C.c_char_p, C.c_size_t, P),
    'context_get_primary_image_handle': (Error, P, OUT),
    'image_handle_get_width': (C.c_int, P),
    'image_handle_get_height': (C.c_int, P),
    'image_handle_get_list_of_thumbnail_IDs': (C.c_int, P, C.POINTER(C.c_uint32), C.c_int),
    'image_handle_get_thumbnail': (Error, P, C.c_uint32, OUT),
    'image_handle_release': (None, P),
    'decode_image': (Error, P, OUT, C.c_int, C.c_int, P),
    'image_get_plane_readonly': (P, P, C.c_int, C.POINTER(C.c_int)),
    'image_release': (None, P),
}


@cache
def library():
    """libheif, or None where it is not installed."""
    try:
        lib = C.CDLL('libheif.so.1')
    except OSError:
        return None
    for name, (result, *arguments) in _SIGNATURES.items():
        function = getattr(lib, 'heif_' + name)
        function.restype, function.argtypes = result, arguments
    return lib


def _size(lib, handle) -> tuple[int, int]:
    return lib.heif_image_handle_get_width(handle), lib.heif_image_handle_get_height(handle)


@contextmanager
def _preview(head: bytes):
    """(library, handle of the preview, size of the picture it stands for), or None."""
    lib = library() if head[4:8] == b'ftyp' else None
    if lib is None:
        yield None
        return
    context, main, small = P(lib.heif_context_alloc()), P(), P()
    try:
        first = C.c_uint32()
        found = (not lib.heif_context_read_from_memory_without_copy(context, head, len(head), None).code
                 and not lib.heif_context_get_primary_image_handle(context, C.byref(main)).code
                 and lib.heif_image_handle_get_list_of_thumbnail_IDs(main, C.byref(first), 1)
                 and not lib.heif_image_handle_get_thumbnail(main, first, C.byref(small)).code)
        yield (lib, small, _size(lib, main)) if found else None
    finally:
        for handle in (small, main):
            if handle:
                lib.heif_image_handle_release(handle)
        lib.heif_context_free(context)


def preview_sizes(head: bytes) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """(size of the preview, size of the picture), both as shown, without decoding anything."""
    with _preview(head) as found:
        if found is None:
            return None
        lib, small, main = found
        return _size(lib, small), main


def preview_pixels(head: bytes) -> tuple[bytes, int, int, int] | None:
    """The preview as (RGB bytes, width, height, bytes per row), turned the way it is to be shown."""
    with _preview(head) as found:
        if found is None:
            return None
        lib, small, _main = found
        image, stride = P(), C.c_int()
        if lib.heif_decode_image(small, C.byref(image), RGB, INTERLEAVED, None).code:
            return None             # it reaches past what was read
        try:
            width, height = _size(lib, small)
            plane = lib.heif_image_get_plane_readonly(image, INTERLEAVED, C.byref(stride))
            return C.string_at(plane, stride.value * height), width, height, stride.value
        finally:
            lib.heif_image_release(image)
