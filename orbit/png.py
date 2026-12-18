"""Redimensionnement PNG sans dépendance, utilisé comme repli.

Les captures ADB sont le plus souvent des PNG 8 bits non entrelacés. Le
redimensionneur accepte les couleurs gris, RGB, indexée et RGBA, ainsi que les
cinq filtres PNG. Les formats exotiques restent refusés : l'appelant garde alors
l'image d'origine plutôt que de produire une image corrompue.
"""

from __future__ import annotations

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def _paeth(left: int, up: int, up_left: int) -> int:
    estimate = left + up - up_left
    dl, du, dul = abs(estimate - left), abs(estimate - up), abs(estimate - up_left)
    if dl <= du and dl <= dul:
        return left
    return up if du <= dul else up_left


def _unfilter(kind: int, raw: bytes, previous: bytes | None, bpp: int) -> bytes:
    if kind == 0:
        return raw
    if kind not in {1, 2, 3, 4}:
        raise ValueError("filtre PNG inconnu")
    result = bytearray(len(raw))
    for index, value in enumerate(raw):
        left = result[index - bpp] if index >= bpp else 0
        up = previous[index] if previous is not None else 0
        up_left = previous[index - bpp] if previous is not None and index >= bpp else 0
        if kind == 1:
            predictor = left
        elif kind == 2:
            predictor = up
        elif kind == 3:
            predictor = (left + up) // 2
        else:
            predictor = _paeth(left, up, up_left)
        result[index] = (value + predictor) & 255
    return bytes(result)


def _decode(data: bytes):
    if not data.startswith(SIGNATURE):
        raise ValueError("PNG invalide")
    offset = len(SIGNATURE)
    header = None
    palette = b""
    transparency = b""
    compressed = bytearray()
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        end = offset + 12 + length
        if end > len(data):
            raise ValueError("chunk PNG tronqué")
        kind = data[offset + 4:offset + 8]
        payload = data[offset + 8:offset + 8 + length]
        if kind == b"IHDR":
            header = payload
        elif kind == b"PLTE":
            palette = payload
        elif kind == b"tRNS":
            transparency = payload
        elif kind == b"IDAT":
            compressed.extend(payload)
        elif kind == b"IEND":
            break
        offset = end
    if header is None or len(header) != 13:
        raise ValueError("IHDR absent")
    width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", header)
    if not width or not height or depth != 8 or color not in _CHANNELS:
        raise ValueError("format PNG non pris en charge")
    if compression or filtering or interlace:
        raise ValueError("PNG compressé ou entrelacé non pris en charge")
    channels = _CHANNELS[color]
    raw = zlib.decompress(bytes(compressed))
    stride = width * channels
    if len(raw) != height * (stride + 1):
        raise ValueError("données PNG incohérentes")
    rows: list[bytes] = []
    previous = None
    for y in range(height):
        start = y * (stride + 1)
        row = _unfilter(raw[start], raw[start + 1:start + 1 + stride], previous, channels)
        previous = row
        rgba = bytearray(width * 4)
        for x in range(width):
            if color == 0:
                value = row[x]
                pixel = (value, value, value, 255)
            elif color == 2:
                index = x * 3
                pixel = (row[index], row[index + 1], row[index + 2], 255)
            elif color == 3:
                index = row[x]
                if index * 3 + 2 >= len(palette):
                    raise ValueError("index de palette invalide")
                alpha = transparency[index] if index < len(transparency) else 255
                pixel = (palette[index * 3], palette[index * 3 + 1], palette[index * 3 + 2], alpha)
            elif color == 4:
                value, alpha = row[x * 2:x * 2 + 2]
                pixel = (value, value, value, alpha)
            else:
                index = x * 4
                pixel = tuple(row[index:index + 4])
            rgba[x * 4:x * 4 + 4] = bytes(pixel)
        rows.append(bytes(rgba))
    return width, height, rows


def resize_png(data: bytes, max_width: int) -> bytes | None:
    """Réduit un PNG à ``max_width`` avec un échantillonnage au plus proche.

    Renvoie ``None`` pour un format non pris en charge ou des données invalides.
    """
    try:
        width, height, rows = _decode(data)
        target_width = max(1, min(width, int(max_width)))
        if target_width == width:
            return data
        target_height = max(1, round(height * target_width / width))
        output = bytearray()
        for y in range(target_height):
            source_y = min(height - 1, y * height // target_height)
            source = rows[source_y]
            output.append(0)  # filtre None pour chaque ligne de sortie
            for x in range(target_width):
                source_x = min(width - 1, x * width // target_width)
                output.extend(source[source_x * 4:source_x * 4 + 4])
        header = struct.pack(">IIBBBBB", target_width, target_height, 8, 6, 0, 0, 0)
        return (SIGNATURE + _chunk(b"IHDR", header)
                + _chunk(b"IDAT", zlib.compress(bytes(output), 9))
                + _chunk(b"IEND", b""))
    except (ValueError, struct.error, zlib.error, IndexError, TypeError):
        return None
