"""Generate the 17000 rectangle sketch's two displayed size dimensions."""

from pathlib import Path
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
DISPLAYS = run_path(str(HERE.parent / "resolved-displays" / "encode-displays.py"))
LAYOUT, DECL, le = DISPLAYS["Layout"], DISPLAYS["DECL"], DISPLAYS["le"]


def style(length, *, horizontal):
    title = "moDisplayDistanceDim_c"
    position = (length / 2, -0.008, 0.0) if horizontal else (-0.008, length / 2, 0.0)
    typed = DISPLAYS["dimension_style"](title, 200, position, 18)
    header = DECL(title)
    fields = bytearray(typed[len(header):])
    pack_into("<I", fields, 37, 11 if horizontal else 10)
    return (le("H", 0x80e1) if horizontal else header) + fields


def handle(length, *, horizontal):
    header = le("H", 0x80e3) if horizontal else DECL("moSkDimHandleValG2_c")
    fields = LAYOUT(338)
    fields.set(0, "6H", 0x00b9, int(horizontal), 0, 1, 1, 0)
    for offset in (12, 16, 20, 24, 290, 334):
        fields.text(offset)
    small_angle = 6.123233995736766e-17
    axes = (small_angle, -1.0) if horizontal else (-1.0, small_angle)
    fields.set(28, "2d", *axes)
    fields.set(52, "2d", 0.5, 0.008 if horizontal else 0.007999999999999998)
    fields.set(76, "d", -1.0)
    first = 132 if horizontal else 140
    fields.set(first, "d", length)
    fields.set(first + 24, "d", length)
    fields.set(214, "4H", 4, 2, 3, 2)
    fields.set(222 if horizontal else 230, "d", 1.0)
    fields.set(274, "4H", 2, 2, 0x427, 0x8000)
    fields.set(298, "id4Id", -1, length, 8, 16, 1, 1, length)
    return header + DISPLAYS["handle_component"]() + fields.raw


def favorite(*, horizontal):
    fields = DISPLAYS["favorite_base"](radial=False)
    if horizontal:
        pack_into("<I", fields, 342, 0x32af)
    return (le("H", 0x80e5) if horizontal else DECL("moFavoriteHandle_c")) + fields


def sketch_settings():
    fields = LAYOUT(174)
    fields.set(12, "2H3I", 2, 1, 5, 6, 5)
    fields.set(28, "11I", *([1] * 11))
    fields.set(76, "I", 1)
    fields.text(88)
    fields.set(92, "HfiiI", 0xffff, -1.0, -1, 1, 0xffffffff)
    fields.set(134, "2I", 10, 1)
    fields.set(170, "2H", 0x8052, 1)
    return fields.raw


def encode(width, height):
    """Serialize sketch height/width presentation from metre dimensions."""
    vertical = style(height, horizontal=False) + handle(height, horizontal=False) + favorite(horizontal=False)
    horizontal = style(width, horizontal=True) + handle(width, horizontal=True) + favorite(horizontal=True)
    return bytes(vertical + horizontal + sketch_settings())
