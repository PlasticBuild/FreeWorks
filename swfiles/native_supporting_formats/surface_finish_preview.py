"""Render the machining-required symbol and roughness in a native RLE8 DIB."""

from itertools import groupby
from math import ceil, hypot
from struct import pack


WIDTH, HEIGHT = 940, 676
PALETTE = b"".join(bytes((shade, shade, shade, 0)) for shade in range(256))

SEGMENTS = (
    (0, 0, 54, 0), (54, 0, 54, 45), (54, 45, 54, 90),
    (0, 90, 54, 90), (0, 45, 0, 90), (0, 0, 0, 45), (0, 45, 54, 45),
)
DIGITS = ("012345", "12", "01346", "01236", "1256", "02356", "023456", "012", "0123456", "012356")


def _stroke(rows, x1, y1, x2, y2, radius):
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    margin = ceil(radius + 1)
    for y in range(max(0, min(y1, y2) - margin), min(HEIGHT, max(y1, y2) + margin + 1)):
        row = rows[y]
        for x in range(max(0, min(x1, x2) - margin), min(WIDTH, max(x1, x2) + margin + 1)):
            t = ((x - x1) * dx + (y - y1) * dy) / length_sq if length_sq else 0
            t = min(1, max(0, t))
            distance = hypot(x - x1 - t * dx, y - y1 - t * dy)
            shade = round(min(1, max(0, distance - radius + 0.5)) * 255)
            row[x] = min(row[x], shade)


def _compressed(rows):
    output = bytearray()
    for row in reversed(rows):  # DIB scanlines with a positive height start at the bottom.
        for shade, run in groupby(row):
            packets, remainder = divmod(sum(1 for _ in run), 255)
            output.extend(bytes((255, shade)) * packets)
            if remainder:
                output.extend((remainder, shade))
        output.extend((0, 0))  # End of line.
    output.extend((0, 1))  # End of bitmap.
    return output


def bitmap(value):
    rows = [bytearray(b"\xff" * WIDTH) for _ in range(HEIGHT)]
    for x1, y1, x2, y2 in ((275, 370, 405, 552), (405, 552, 655, 190), (275, 370, 531, 370)):
        _stroke(rows, x1, y1, x2, y2, 2)
    for x, digit in zip((305, 410), (value[0], value[-1]), strict=True):
        for segment in DIGITS[int(digit)]:
            x1, y1, x2, y2 = SEGMENTS[int(segment)]
            _stroke(rows, x + x1, 240 + y1, x + x2, 240 + y2, 5)
    _stroke(rows, 386, 330, 386, 330, 6)
    pixels = _compressed(rows)
    header = pack("<IiiHHIIiiII", 40, WIDTH, HEIGHT, 1, 8, 1, len(pixels), 0, 0, 0, 0)
    return header + PALETTE + pixels
