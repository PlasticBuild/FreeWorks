"""Encode the measured Century Gothic Detail glyph records."""

from struct import Struct


GLYPH = Struct("<HIIffff6sfHH")
DELIMITER = Struct("<I4dI")
FLOAT = Struct("<f")
RUN_METRICS = (-0.0004472222222222222, 0.00027222222222222226,
               0.0012055555555555556, 0.00023333333333333333)
HEIGHT = 0.004525694530457258
SIZE = 0.0035000001080334187
DESCENDER = 0.0010256944224238396
ADVANCE = {
    " ": 266, ":": 266, "1": 532, "4": 532, "A": 710, "B": 551, "C": 780,
    "D": 714, "E": 515, "I": 217, "L": 443, "S": 478, "T": 409,
}


def _f32(value):
    return FLOAT.unpack(FLOAT.pack(value))[0]


def _advance(character):
    return _f32(ADVANCE[character] * .0035 / 720)


def _row(alias, ordinal, character, x):
    return GLYPH.pack(alias, ordinal, ordinal, HEIGHT, _advance(character), SIZE,
                      DESCENDER, bytes(6), x, 0, ord(character))


def _run(alias, text, line, trailing_ordinal=None):
    rows = []
    x = width = 0.
    for ordinal, character in enumerate(text):
        rows.append(_row(alias, ordinal, character, x))
        advance = _advance(character)
        x += advance
        width = _f32(width + advance)
    rows.append(DELIMITER.pack(0, *RUN_METRICS, line))
    if trailing_ordinal is not None:
        # The trailing spacing record uses the binary32 run width.
        rows.append(_row(alias, trailing_ordinal, " ", width))
    return b"".join(rows)


def glyph_slices(alias, symbol, *, aliased_text_owner=False):
    """Return four typed slices relative to the owning moTextDataLabel_c."""
    if not 0x8000 <= alias < 0xffff or symbol not in ("A", "B"):
        raise ValueError("Expected a glyph class alias and a measured Detail letter")
    # The second child uses a two-byte alias in place of the 23-byte declaration.
    shift = -21 if aliased_text_owner else 0
    return {
        239 + shift: _run(alias, "DETAIL", 0, 8),
        767 + shift: _run(alias, symbol, 1),
        1213 + shift: _run(alias, "SCALE", 2, 29),
        1709 + shift: _run(alias, "4 : 1", 3),
    }
