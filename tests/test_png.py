from __future__ import annotations

import struct
import unittest
import zlib

from orbit.png import resize_png
from orbit.screen import png_size


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (struct.pack(">I", len(payload)) + kind + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))


def _png(width: int, height: int, color: int, raw: bytes) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b""))


def _rgb(width: int, height: int) -> bytes:
    rows = []
    for y in range(height):
        row = bytes((x * 17 + y * 31 + channel * 53) % 256
                    for x in range(width) for channel in range(3))
        rows.append(b"\x00" + row)
    return _png(width, height, 2, b"".join(rows))


def _filtered_rgba() -> bytes:
    width = height = 3
    bpp = 4
    rows = [bytes((x * 30 + y * 40 + channel * 50) % 256
                  for x in range(width) for channel in range(4))
            for y in range(height)]
    encoded = []
    previous = bytes(width * bpp)
    for y, row in enumerate(rows):
        kind = y % 3
        if kind == 0:
            filtered = row
        elif kind == 1:
            filtered = bytes((value - (row[index - bpp] if index >= bpp else 0)) & 255
                             for index, value in enumerate(row))
        else:
            filtered = bytes((value - previous[index]) & 255
                             for index, value in enumerate(row))
        encoded.append(bytes([kind]) + filtered)
        previous = row
    return _png(width, height, 6, b"".join(encoded))


class PngResizeTest(unittest.TestCase):
    def test_rgb_dimensions(self):
        result = resize_png(_rgb(12, 6), 6)
        self.assertIsNotNone(result)
        self.assertEqual(png_size(result or b""), (6, 3))

    def test_rgba_and_filtered_rows(self):
        result = resize_png(_filtered_rgba(), 2)
        self.assertIsNotNone(result)
        self.assertEqual(png_size(result or b""), (2, 2))

    def test_unsupported_interlace_is_refused(self):
        data = bytearray(_rgb(4, 3))
        data[28] = 1  # champ interlace de IHDR
        self.assertIsNone(resize_png(bytes(data), 2))


if __name__ == "__main__":
    unittest.main()
