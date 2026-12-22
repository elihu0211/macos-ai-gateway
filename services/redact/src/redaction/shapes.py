"""The types the modules of this package share."""
from __future__ import annotations

from collections.abc import Callable

import numpy as np
from numpy.typing import NDArray
from PIL import Image

Box = tuple[int, int, int, int]  # x0, y0, x1, y1 in pixels; the right and bottom edges are not part of the box
Polygon = tuple[tuple[int, int], ...]  # the corners of a character, as the reading gives them
Gray = NDArray[np.int16]  # the brightness of every pixel of a page, signed so that differences do not wrap
Mask = NDArray[np.bool_]
Ink = NDArray[np.uint8]  # a mask as OpenCV makes it: 255 where there is ink, 0 where there is not
Detector = Callable[[Image.Image, list[str]], list[tuple[str, Box]]]  # the faces and barcodes of a picture
