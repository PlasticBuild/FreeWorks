# SPDX-License-Identifier: LGPL-2.1-or-later
"""Relabel the measured full straight section between the witnessed A/B glyphs."""

from math import isclose
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack, unpack_from

from .native_section_move import DEFINITION, DISPLAY, KEYWORDS, _counted, _named_class, _require, inspect

PROPERTIES = "docProps/ISolidWorksInformation.xml"
GLYPH = "<HIIffff6sfHH"
GLYPH_DIMENSIONS = tuple(unpack("<f", bytes.fromhex(raw))[0] for raw in ("474c943b", "4260653b", "9870863a"))
LETTER_WIDTH = {"A": unpack("<f", bytes.fromhex("b230623b"))[0],
                "B": unpack("<f", bytes.fromhex("4f892f3b"))[0]}
DASH_WIDTH = unpack("<f", bytes.fromhex("ac40cb3a"))[0]
PREFIX_ADVANCES = bytes.fromhex("ba47183b4b11243b9c7d783b5e4c023b44438a3ad1d8843bb230623bbf7ba93a")
MODEL_PROPERTY = b'<property name="SW-Config-Model-View-Sheet-List" pid="30"><vt:lpstr>'
FONT = _counted("Century Gothic")


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


def _advance_total(values):
    total = 0.
    for value in values:
        total = _f32(total + value)
    return total


def _metrics(label):
    letter = LETTER_WIDTH[label]
    run = (letter, DASH_WIDTH, letter)
    width = _advance_total(run)
    total = _f32(_advance_total(unpack("<8f", PREFIX_ADVANCES)) + width)
    positions = (0., letter, _f32(letter+DASH_WIDTH))
    return run, width, total, positions


def _splice(positions, member, offset, old, new):
    _require(len(old) == len(new) and offset >= 0 and member[offset:offset+len(old)] == old,
             f"Expected a qualified native label field at offset {offset}")
    positions[offset] = new


def _apply(member, positions):
    changed = bytearray(member)
    limit = 0
    for offset, value in sorted(positions.items()):
        _require(offset >= limit and offset + len(value) <= len(member), "Overlapping native label fields")
        changed[offset:offset+len(value)] = value
        limit = offset+len(value)
    return bytes(changed)


def _xml_changes(streams, before, after):
    old, new = (f"Section View {label}-{label}".encode("ascii") for label in (before, after))
    key = streams[KEYWORDS]
    match, replacement = (b'<View id="0" Name="'+value+b'" Description="Default">' for value in (old, new))
    _require(key.count(match) == key.count(old) == 2, "Expected the two measured Section view index rows")
    value = streams[PROPERTIES]
    _require(value.count(MODEL_PROPERTY) == 1 and value.count(old) == 1,
             "Expected a single native configured-model view property")
    begin = value.index(MODEL_PROPERTY)+len(MODEL_PROPERTY)
    end = value.index(b"</vt:lpstr></property>", begin)
    property_field = value[begin:end]
    anchor, next_anchor = (b"@"+name+b"@CheckA4" for name in (old, new))
    _require(property_field.count(anchor) == 1 and b".SLDPRT" in property_field,
             "The section property does not bind the measured sheet and native model")
    value = value[:begin] + property_field.replace(anchor, next_anchor) + value[end:]
    return {KEYWORDS: key.replace(match, replacement), PROPERTIES: value}


def rewrite_streams(streams, label):
    """Return fixed-length stream edits for the measured A/B label and font."""
    _require(label in LETTER_WIDTH, "Only measured Section labels A and B are supported")
    _require(PROPERTIES in streams, "Native drawing properties lack the measured view binding")
    arrangement = inspect(streams)
    before = arrangement.label
    definition, display = (streams[key] for key in (DEFINITION, DISPLAY))
    first_line = _named_class(definition, "moDrSectionLine_c")
    label_owner = _named_class(definition, "moSectionViewLabel_c")
    text = _named_class(definition, "moTextDataLabel_c")
    _require(first_line < label_owner < text and text-label_owner == 689,
             "The section label classes are outside the measured record graph")
    _require(definition[first_line+25:first_line+55] == _counted("Section Line1")
             and unpack_from("<I", definition, first_line+63) == (16,),
             "Expected the original Section Line1 owner")
    _require(display[6438:6494].count(FONT) == 1 and display[6560:6566] == pack("<HI", 1, 11)
             and display[6566:6598] == PREFIX_ADVANCES,
             "The displayed Section label uses a different font or text run")

    (old_run, old_width, old_total, old_positions), (run, width, total, positions) = (
        _metrics(char) for char in (before, label)
    )
    old_pair, pair = (f"{char}-{char}" for char in (before, label))
    definition_edits = {}
    for offset, old, new in ((first_line+198, _counted(before), _counted(label)),
                             (label_owner+553, pack("<f", old_total), pack("<f", total)),
                             (text+615, pack("<f", old_width), pack("<f", width)),
                             (text+647, _counted(old_pair), _counted(pair)),
                             (text+677, pack("<f", old_width), pack("<f", width)),
                             (text+1843, _counted(old_pair), _counted(pair))):
        _splice(definition_edits, definition, offset, old, new)
    alias, = unpack_from("<H", definition, text+813)
    _require(alias in (0x80B9, 0x80BD), "Unexpected native Section label glyph alias")
    height, size, descender = GLYPH_DIMENSIONS
    for index in range(3):
        offset = text+813+40*index
        common = (alias, index, index, height)
        old = pack(GLYPH, *common, old_run[index], size, descender, bytes(6), old_positions[index], 0, ord(old_pair[index]))
        new = pack(GLYPH, *common, run[index], size, descender, bytes(6), positions[index], 0, ord(pair[index]))
        _splice(definition_edits, definition, offset, old, new)

    display_edits = {}
    position_at = arrangement.definition[3][0]
    label_x, = unpack_from("<d", definition, position_at)
    observed, = unpack_from("<d", display, 6494)
    _require(isclose(observed, label_x-old_total/2, rel_tol=0, abs_tol=1e-12),
             "The display text and measured centered section label disagree")
    for offset in (4513, 4669):
        _splice(display_edits, display, offset, _counted(before), _counted(label))
    _splice(display_edits, display, 6494, pack("<d", observed), pack("<d", label_x-total/2))
    _splice(display_edits, display, 6534, _counted(f"SECTION {old_pair}"), _counted(f"SECTION {pair}"))
    _splice(display_edits, display, 6598, pack("<3f", *old_run), pack("<3f", *run))
    xml_edits = _xml_changes(streams, before, label)
    if before == label:
        return {}
    edited = {DEFINITION: _apply(definition, definition_edits), DISPLAY: _apply(display, display_edits), **xml_edits}
    after = inspect({**streams, **edited})
    _require(after.label == label and after.x_m == arrangement.x_m, "Section position changed during relabel")
    _require(all(len(data) == len(streams[key]) for key, data in edited.items()), "A relabel changed native record lengths")
    return edited


def rewrite(payload, label, *, codec=None):
    """Rewrite this measured native Section label using the existing archive repacker."""
    if codec is None:
        codec = run_path(str(Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"))
    archive = codec["parse_archive"](payload)
    members = {name: row.expanded for name, row in archive.streams.items()}
    edited = rewrite_streams(members, label)
    if not edited:
        return payload
    output = codec["rewrite_archive"](archive, edited, relocate=True)
    checked = codec["parse_archive"](output)
    _require(checked.streams.keys() == archive.streams.keys(), "The native drawing member inventory changed")
    for name, original in archive.streams.items():
        row = checked.streams[name]
        _require(row.expanded == edited.get(name, original.expanded), f"Invalid relabeled native member {name}")
        if name not in edited:
            _require(payload[original.payload:original.end] == output[row.payload:row.end],
                     f"Untargeted packed native member {name} changed")
    return output
