"""The image formats the services take."""

# For Pillow's Image.open(formats=...). By itself it opens about 40 formats, most of which nobody scans to and each of
# which is one more parser for a hostile file; EPS even starts Ghostscript when the machine has it.
FORMATS = ("PNG", "JPEG", "TIFF", "WEBP", "BMP")
NAMES = "PNG, JPEG, TIFF, WebP or BMP"


def media_type(head: bytes) -> str | None:
    """By content, not by file name or by what the caller claims."""
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"BM"):
        return "image/bmp"
    return None
