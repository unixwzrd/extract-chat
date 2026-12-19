"""Offline first-page previews for local PDFs on macOS. No PDF scripts or web views."""

from contextlib import ExitStack
import ctypes as ct
from functools import lru_cache
import math
from pathlib import Path
import struct
import sys
import zlib


# Core Graphics uses doubles for CGFloat on 64-bit macOS.
class _Rect(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("x", "y", "width", "height")]


class _Transform(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("a", "b", "c", "d", "tx", "ty")]


@lru_cache(maxsize=1)
def _quartz() -> ct.CDLL:
    cg = ct.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    ptr, size = ct.c_void_p, ct.c_size_t
    # Read the bounded input through a data provider; never resolve a URL from the PDF.
    signatures = {
        "CGDataProviderCreateWithFilename": (ptr, ct.c_char_p),
        "CGPDFDocumentCreateWithProvider": (ptr, ptr),
        "CGPDFDocumentIsEncrypted": (ct.c_bool, ptr),
        "CGPDFDocumentGetPage": (ptr, ptr, size),
        "CGPDFPageGetBoxRect": (_Rect, ptr, ct.c_int),
        "CGPDFPageGetRotationAngle": (ct.c_int, ptr),
        "CGPDFPageGetDrawingTransform": (_Transform, ptr, ct.c_int, _Rect, ct.c_int, ct.c_bool),
        "CGColorSpaceCreateDeviceRGB": (ptr,),
        "CGBitmapContextCreate": (ptr, ptr, size, size, size, size, ptr, ct.c_uint),
        "CGContextConcatCTM": (None, ptr, _Transform),
        "CGContextDrawPDFPage": (None, ptr, ptr),
        **{name + "Release": (None, ptr) for name in ("CGDataProvider", "CGPDFDocument", "CGColorSpace", "CGContext")},
    }
    for name, (result, *args) in signatures.items():
        function = getattr(cg, name)
        function.restype, function.argtypes = result, args
    return cg


def _png(width: int, height: int, pixels: bytes) -> bytes:
    """Encode opaque RGBX rows without an additional image dependency."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    rgb = bytearray(pixels)
    del rgb[3::4]
    stride = width * 3
    rows = b"".join(b"\0" + rgb[i:i + stride] for i in range(0, len(rgb), stride))
    header = struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def first_page_png(path: Path) -> bytes | None:
    """Best effort only. Locked, malformed or oversized files keep their original links."""
    if sys.platform != "darwin":
        return None
    try:
        if path.stat().st_size > 64 * 1024 * 1024:
            return None
        with path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                return None
        cg = _quartz()
    except (OSError, AttributeError):
        return None

    with ExitStack() as stack:
        provider = cg.CGDataProviderCreateWithFilename(bytes(path))
        if not provider:
            return None
        stack.callback(cg.CGDataProviderRelease, provider)
        doc = cg.CGPDFDocumentCreateWithProvider(provider)
        if not doc:
            return None
        stack.callback(cg.CGPDFDocumentRelease, doc)
        if cg.CGPDFDocumentIsEncrypted(doc):
            return None
        page = cg.CGPDFDocumentGetPage(doc, 1)
        if not page:
            return None
        crop = 1  # kCGPDFCropBox
        box = cg.CGPDFPageGetBoxRect(page, crop)
        w, h = box.width, box.height
        if not all(math.isfinite(v) and v > 0 for v in (w, h)):
            return None
        if cg.CGPDFPageGetRotationAngle(page) % 180:
            w, h = h, w
        width, height = (max(1, round(v / max(w, h) * 1200)) for v in (w, h))
        space = cg.CGColorSpaceCreateDeviceRGB()
        if not space:
            return None
        stack.callback(cg.CGColorSpaceRelease, space)
        pixels = ct.create_string_buffer(width * height * 4)
        ct.memset(pixels, 255, len(pixels))
        context = cg.CGBitmapContextCreate(pixels, width, height, 8, width * 4, space, 5)  # RGBX
        if not context:
            return None
        stack.callback(cg.CGContextRelease, context)
        transform = cg.CGPDFPageGetDrawingTransform(page, crop, _Rect(0, 0, width, height), 0, True)
        cg.CGContextConcatCTM(context, transform)
        cg.CGContextDrawPDFPage(context, page)
        return _png(width, height, pixels.raw)
