"""The image formats the services take."""

# For Pillow's Image.open(formats=...). By itself it opens about 40 formats, most of which nobody scans to and each of
# which is one more parser for a hostile file; EPS even starts Ghostscript when the machine has it.
FORMATS = ("PNG", "JPEG", "TIFF", "WEBP", "BMP")
NAMES = "PNG, JPEG, TIFF, WebP or BMP"
