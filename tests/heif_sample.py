"""A picture with a stored preview in the HEIC/AVIF container, written with libheif, if it can encode AVIF here."""
import ctypes as C

from gatalog import heif

AV1, RGB, INTERLEAVED = 4, 1, 10


def _image(lib, w, h, rgb):
    image, stride = C.c_void_p(), C.c_int()
    lib.heif_image_create(w, h, RGB, INTERLEAVED, C.byref(image))
    lib.heif_image_add_plane(image, INTERLEAVED, w, h, 8)
    lib.heif_image_get_plane.restype = C.c_void_p
    plane = lib.heif_image_get_plane(image, INTERLEAVED, C.byref(stride))
    for y in range(h):
        C.memmove(plane + y * stride.value, bytes(rgb) * w, 3 * w)
    return image


def write(path, main=(255, 0, 0), preview=(0, 0, 255), size=(640, 480), box=320) -> bool:
    """False where it cannot be written."""
    lib = heif.library()
    if lib is None:
        return False
    for name in ("heif_context_get_encoder_for_format", "heif_image_create", "heif_image_add_plane",
                 "heif_context_encode_image", "heif_context_encode_thumbnail", "heif_context_write_to_file"):
        getattr(lib, name).restype = heif.Error
    context, encoder, handle, small = C.c_void_p(lib.heif_context_alloc()), C.c_void_p(), C.c_void_p(), C.c_void_p()
    if lib.heif_context_get_encoder_for_format(context, AV1, C.byref(encoder)).code:
        return False
    lib.heif_context_encode_image(context, _image(lib, *size, main), encoder, None, C.byref(handle))
    if box:
        lib.heif_context_encode_thumbnail(context, _image(lib, *size, preview), handle, encoder, None, box,
                                          C.byref(small))
    return not lib.heif_context_write_to_file(context, path.encode()).code
