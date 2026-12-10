"""Serialize the typed text units and attachment for the measured Detail A label."""

from struct import pack, pack_into, unpack_from

from .detail_glyphs import DESCENDER, HEIGHT, RUN_METRICS, SIZE, _advance, _f32, glyph_slices
from .detail_history import anchor, class_tag, require, wide
from .detail_label_header import ATTACH_POINT, FOLDER_REF, LABEL_TEMPLATE, PAPER_ANCHOR, VIEW_REF, author_label_header


TEXT_ALIAS = 0x8118
LINE_ALIAS = 0x80a5
GLYPH_ALIAS = 0x80a7
UNITS = ((0, 7, "DETAIL"), (9, 17, "A"), (20, 28, "SCALE"), (30, 39, "4 : 1"))


def _text_width(text):
    width = 0.
    for character in text:
        width = _f32(width + _advance(character))
    return width


def _line_head(template, first, last, width):
    result = bytearray(template)
    pack_into("<2I", result, 0, first, last)
    pack_into("<f", result, 12, width)
    return result


def _unit(template, index, x):
    first, last, text = UNITS[index]
    tag = class_tag("moTextDataLabel_c") if index == 0 else pack("<H", TEXT_ALIAS)
    width = _text_width(text)
    return (tag + pack("<2I4f6xf6x", first, last, HEIGHT, width, SIZE, DESCENDER, x)
            + wide("") + wide(text) + pack("<4H", 0x80a1, 0x80a3, len(text) + 1, LINE_ALIAS)
            + _line_head(template, 0, len(text) - 1, width))


def _attachment_tail(front):
    attach_tag = class_tag("moAttachPointData_c")
    favorite_tag = class_tag("moFavoriteHandle_c")
    attach_at, favorite_at = (anchor(front, tag) for tag in (attach_tag, favorite_tag))
    formatting = bytearray(front[attach_at - 189:attach_at])
    attach_body = attach_at + len(attach_tag) + 127
    attach_tail = bytearray(front[attach_body:attach_body + 319])
    end = bytearray(front[favorite_at - 38:favorite_at])
    style_start = favorite_at + len(favorite_tag)
    style = front[style_start:style_start + 52]
    require(unpack_from("<H", formatting, 4) == (0x89,) and
            unpack_from("<I", formatting, 0x7d) == (0xffffffff,) and
            unpack_from("<I", formatting, 0x89) == (11,) and wide("$$.") in formatting and
            attach_tail.endswith(wide("")[:3]) and unpack_from("<H", end, 20) == (0x41,) and
            style == pack("<2I", 2, 0xffffffff) + bytes(32) + bytes([255]) * 12,
            "Unexpected inherited Front attachment layout")
    pack_into("<H", formatting, 4, 0x010e)
    pack_into("<I", formatting, 0x7d, 0)
    pack_into("<I", formatting, 0x89, 14)
    pack_into("<3d", formatting, 0x9f, *PAPER_ANCHOR)
    attach_tail[0x112:0x132] = bytes(32)
    pack_into("<H", end, 20, 1)

    template = wide(LABEL_TEMPLATE)
    # The tiny first double has the stable recorded value for this placement.
    placement = (pack("<6dH2d", *PAPER_ANCHOR, *ATTACH_POINT, VIEW_REF,
                      -7.574178091316389e-16, .0004149999999999987) + bytes(61))
    favorite = (pack("<IH", 0, VIEW_REF) + template + bytes(4)
                + b"".join(wide(text) for _, _, text in UNITS) + 11 * wide("") + bytes(30))
    return (pack("<I4d", 0, *RUN_METRICS) + formatting + pack("<H", 0x80b4) + placement
            + attach_tail + template[3:] + end + pack("<H", 0x80b6) + style + favorite)


def author_label(front):
    line_tag = class_tag("moTextDataLineHead_c")
    line_at = anchor(front, line_tag) + len(line_tag)
    template = front[line_at:line_at + 148]
    require(len(template) == 148 and wide("$$.") in template, "Missing Front label text line format")
    glyphs = glyph_slices(GLYPH_ALIAS, "A")
    line_two_width = sum(_advance(character) for character in "SCALE 4 : 1")
    line_two = pack("<H", LINE_ALIAS) + _line_head(template, 20, 39, line_two_width)
    tail = _attachment_tail(front)
    require(len(tail) == 1064, "Unexpected Detail text attachment size")
    bridge = pack("<10H", 1, 0x80bd, 0, FOLDER_REF, VIEW_REF, 0x80bf, 0x80c1, 2, 0x80c3, 0)
    return (author_label_header(front) + _unit(template, 0, 0.) + glyphs[239]
            + _unit(template, 1, _text_width("DETAIL ")) + glyphs[767]
            + line_two + _unit(template, 2, 0.) + glyphs[1213]
            + _unit(template, 3, _text_width("SCALE ")) + glyphs[1709] + tail + bridge)
