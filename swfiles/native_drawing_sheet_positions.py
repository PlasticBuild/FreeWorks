# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite paper placement in the measured two-sheet Front-view drawing family."""

from dataclasses import dataclass, replace
from functools import lru_cache
from math import hypot, isclose, isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree import ElementTree


DEFINITION = 'Contents/Definition'
HEADER = 'Header2'
DISPLAY = 'Contents/DisplayLists'
TABS = 'SheetPreviews/SheetNames'
KEYWORDS = 'swXmlContents/KeyWords'
MODEL = 'freeworks-drawing-cylinder-r10.sldprt'
FRONT = '*Front'.encode('utf-16-le')
SHEET_TAG = b'\xff\xff\x01\x00\x09\x00moDrSheet'
ABSOLUTE_TAG = b'\xff\xff\x01\x00\x0e\x00moAbsoluteView'
DISPLAY_TAG = 'UOUS'.encode('utf-16-le') + pack('<2I', 80, 4)
BUCKET_SLOTS = (0, 24, 57, 81, 114, 138, 171, 195, 270, 294, 327, 351,
                384, 408, 441, 465, 525, 562, 578, 594, 610, 909)
DIRECT_X = (-3576, -757, -592)
INVERSE_X = (-3527, -2799)
BOUNDS_X = (-656, -640, -624, -608, -74, -58)
OUTLINE_MARGIN = .0042


@dataclass(frozen=True)
class View:
    page: str
    sheet_id: int
    name: str
    view_id: int
    x_m: float
    y_m: float
    scale: float
    radius_m: float
    orientation: int
    label_width: float
    label_drop: float
    label_slots: tuple[int, ...]
    display_start: int
    note_slots: tuple[int, ...]


@dataclass(frozen=True)
class Drawing:
    active: int
    views: tuple[View, ...]
    header_growth: int


@lru_cache(maxsize=1)
def archive_codec():
    return run_path(str(Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def counted(text):
    units = text.encode('utf-16-le')
    return b'\xff\xfe\xff' + bytes((len(units) // 2,)) + units


def positions(data, marker, start=0, end=None):
    end = len(data) if end is None else end
    matches = []
    offset = data.find(marker, start, end)
    while offset != -1:
        matches.append(offset)
        offset = data.find(marker, offset + len(marker), end)
    return matches


def ordinal(data, offset, count=1):
    require(0 <= offset <= len(data) - 8 * count, 'A drawing field exceeds its measured record')
    return unpack_from(f'<{count}d', data, offset)


def check(data, offset, *values):
    require(all(isclose(got, expected, rel_tol=0., abs_tol=1e-12)
                for got, expected in zip(ordinal(data, offset, len(values)), values, strict=True)),
            f'A measured drawing operand disagrees at {offset}')


def feature_name(data, name, identity, *, body):
    marker = counted(name)
    matches = []
    for at in positions(data, marker):
        end = at + len(marker)
        if body:
            if data[end:end + 20] in (pack('<dII', sign, identity, 0) + b'\xff\xfe\xff\0' for sign in (-2., 2.)):
                matches.append(at)
        elif at >= 4 and data[at - 4:at] == pack('<I', identity) and data[end + 2:end + 4] == b'\x01\0':
            matches.append(at)
    require(len(matches) == 1, f'No unique {name} owner in the measured archive')
    return matches[0]


def _pages(streams):
    binary = streams[TABS]
    directory = pack('<H', 2) + counted('FreeWorks-Sheet') + counted('Inspection')
    require(len(binary) == len(directory) + 4 and binary.startswith(directory), 'The ordered two-sheet roster changed')
    active, = unpack_from('<I', binary, len(directory))
    require(active in (0, 1) and streams['DWG/DWG_HEADER'] == pack('<3H', 0, 0, 2), 'The selected sheet or DWG roster is invalid')
    xml = streams[KEYWORDS]
    require(len(xml) < 100_000 and b'<!' not in xml, 'Unsupported Keywords envelope')
    try:
        index = ElementTree.fromstring(xml.removeprefix(b'\x86'))
    except ElementTree.ParseError as exc:
        raise ValueError('Malformed native Keywords XML') from exc
    sheets = {entry.get('Name'): entry for entry in index.findall('Sheet')}
    require(len(index.findall('Sheet')) == len(sheets) == 2 and set(sheets) == {'FreeWorks-Sheet', 'Inspection'}
            and len(index.findall('Note')) == 2
            and len(index.findall('View')) == 2, 'The indexed two-sheet objects changed')
    return active, sheets


def _half_widths(view):
    half = view.scale * view.radius_m
    outer = half + OUTLINE_MARGIN
    return half, outer


def _definition_positions(view, coordinate, *, axis=0):
    half, outer = _half_widths(view)
    origin = view.orientation + 8 * axis
    result = {origin + offset: coordinate for offset in DIRECT_X}
    result.update({origin + offset: -coordinate / view.scale for offset in INVERSE_X})
    for offset, delta in zip(BOUNDS_X, (-outer, outer, -half, half, -half, half), strict=True):
        result[origin + offset] = coordinate + delta
    label_shift = (view.label_width, view.label_drop)[axis]
    result.update({offset + 8 * axis: coordinate - label_shift for offset in view.label_slots})
    return result


def _display_positions(view, coordinate, *, axis=0):
    half, outer = _half_widths(view)
    short = .0025 * view.scale
    inner = .005 * view.scale
    long = (view.radius_m + .0025) * view.scale
    tx = (0., 0., 0., -short, 0., 0., 0., short, 0., 0., -inner, -long, 0., 0., inner, long,
          0., -outer, outer, -half, half, 0.)
    ty = (0., short, 0., 0., 0., -short, 0., 0., inner, long, 0., 0., -inner, -long, 0., 0.,
          0., -outer, outer, -half, half, 0.)
    return {view.display_start + 8 * axis + at: coordinate + delta
            for at, delta in zip(BUCKET_SLOTS, (tx, ty)[axis], strict=True)}


def _aggregate(view, x):
    _, outer = _half_widths(view)
    y = view.y_m
    return x, y, 0., x + outer, y + outer, 0., x - outer, y - outer, 0., hypot(outer, outer)


PROFILES = (
    ('FreeWorks-Sheet', 4, 'Drawing View1', 11, 2., 'FWNOTE:54', (.2, .16),
     16557, 4807, .01432778491136896, .01395401660933323, (-5659, -4557, -4525)),
    ('Inspection', 16, 'Drawing View2', 22, 1., 'INSPECT B2', (.195, .145),
     26594, 6034, .00875741388742785, .00482780509178714, (-5202, -4508, -4476)),
)


def inspect(streams, radius_m=.010):
    """Cross-check measured sheet, view, note, model and display ownership."""
    from .native_drawing_sheets import note_length_changes, read_sheets

    layout = read_sheets(streams)
    note_changes = note_length_changes(layout)
    notes = {page.name: page.notes[0] for page in layout.sheets}
    require('_MO_VERSION_17000/History' in streams and {DEFINITION, HEADER, DISPLAY, TABS, KEYWORDS} <= streams.keys(),
            'The native two-sheet members are incomplete')
    definition, header, display = (streams[name] for name in (DEFINITION, HEADER, DISPLAY))
    sheet_declarations = positions(definition, SHEET_TAG)
    require(len(sheet_declarations) == 1, 'Expected one inline native sheet declaration')
    # A native Save rewrites counted dependency paths and can also rename the
    # drawing. Paths shift both leading regions. A title elsewhere in Definition
    # can shift the sheet records independently of the earlier aggregate.
    growth = sheet_declarations[0] - 5801
    header_growth = len(header) - 2683
    require(growth % 2 == 0 and len(definition) - growth - 44 * sum(note_changes) in (50719, 50419)
            and header_growth % 2 == 0 and len(display) == 7095 + 6 * sum(note_changes),
            'Unmeasured two-sheet native record envelope')
    active, sheets = _pages(streams)
    cumulative = (note_changes[0], sum(note_changes))
    require(positions(definition, FRONT) == [row[7] + growth + 44 * shift
                                            for row, shift in zip(PROFILES, cumulative, strict=True)],
            'The two Front orientation records changed')
    require(positions(definition, ABSOLUTE_TAG) == [9357 + growth + 44 * note_changes[0]],
            'Expected the measured inline sheet and view declarations')
    views = []
    for index, row in enumerate(PROFILES):
        label, ident, view_name, view_id, scale, _, _, orientation, bucket, label_width, label_drop, label_roles = row
        note = notes[label]
        view_shift = growth + 44 * cumulative[index]
        page_shift = growth + (44 * note_changes[0] if index else 0)
        orientation += view_shift
        bucket += 6 * sum(note_changes)
        sheet = sheets[label]
        native_views = sheet.findall('View')
        require(sheet.get('Type') == 'Sheet' and sheet.get('id') == sheet.findtext('id') == str(ident)
                and sheet.findtext('PaperSize') == 'A4' and sheet.findtext('ScaleDenominator') == '1.000000'
                and sheet.findtext('ScaleNumerator') == '2.000000' and len(native_views) == 1,
                'A physical A4 sheet or its measured view changed')
        indexed, = native_views
        require(indexed.get('Name') == view_name and indexed.get('Description') == 'Default'
                and PureWindowsPath((indexed.text or '').strip()).name.casefold() == MODEL,
                'The measured view model reference changed')
        page = feature_name(definition, label, ident, body=True)
        view = feature_name(definition, view_name, view_id, body=True)
        for data in (definition, header):
            feature_name(data, label, ident, body=False)
            feature_name(data, view_name, view_id, body=False)
        second_view_prefix = pack('<H', 0x80bc + note_changes[0]) + b'\0\0\x4b\x80'
        require((page - page_shift, view - view_shift) == ((5818, 9381) if ident == 4 else (16877, 20126))
                and definition[page - 4:page] == (b'et\x4b\x80' if ident == 4 else b'\x88\x80\x4b\x80')
                and definition[view - 6:view] == (b'ew\0\0\x4b\x80' if ident == 4 else second_view_prefix)
                and display[bucket - len(DISPLAY_TAG):bucket] == DISPLAY_TAG, 'View or sheet ownership no longer matches')
        note_marker = counted(note.text)
        note_slots = tuple(positions(definition, note_marker))
        require(len(note_slots) == 2 and page < note_slots[0] < note_slots[1] < view < orientation,
                'A sheet note lost its owning record')
        check(definition, note_slots[0] + len(note_marker), *(value / 1000 for value in note.center))
        x, y = ordinal(definition, orientation + DIRECT_X[0], 2)
        check(definition, orientation - 733, scale)
        check(definition, orientation - 568, scale)
        ratio = radius_m / .010
        result = View(label, ident, view_name, view_id, x, y, scale, radius_m, orientation,
                      label_width * ratio, label_drop * ratio,
                      tuple(orientation + role for role in label_roles), bucket, note_slots)
        require(.040 <= x <= .257 and .035 <= y <= .175, 'The view center is outside the qualified A4 range')
        for axis, coordinate in enumerate((x, y)):
            for at, expected in _definition_positions(result, coordinate, axis=axis).items():
                check(definition, at, expected)
            for at, expected in _display_positions(result, coordinate, axis=axis).items():
                check(display, at, expected)
        check(display, bucket, x, y, 0.)
        views.append(result)
    expected = _aggregate(views[active], views[active].x_m)
    check(definition, 2576 + header_growth, *expected)
    check(header, 2523 + header_growth, *expected)
    return Drawing(active, tuple(views), header_growth)


def rewrite(payload, positions_mm, *, radius_mm=10., codec=None):
    """Move one or both sheets' views using X in mm or a pair of (X, Y) mm."""
    require(positions_mm.keys() <= {row[0] for row in PROFILES}, 'Use the measured FreeWorks-Sheet or Inspection view')
    moves = {}
    for page, value in positions_mm.items():
        specified = (value,) if isinstance(value, (int, float)) else value
        require(isinstance(specified, (list, tuple)) and 1 <= len(specified) <= 2
                and all(isinstance(coordinate, (int, float)) and isfinite(coordinate) and low <= coordinate <= high
                        for coordinate, (low, high) in zip(specified, ((40., 257.), (35., 175.)))),
                'Use X from 40 to 257 mm and Y from 35 to 175 mm')
        moves[page] = tuple(coordinate / 1000. for coordinate in specified)
    codec = archive_codec() if codec is None else codec
    archive = codec['parse_archive'](payload)
    streams = {name: item.expanded for name, item in archive.streams.items()}
    before = inspect(streams, radius_mm / 1000)
    buffered = {name: bytearray(streams[name]) for name in (DEFINITION, HEADER, DISPLAY)}
    final = []
    for index, view in enumerate(before.views):
        initial = view.x_m, view.y_m
        specified = moves.get(view.page, ())
        wanted = specified + initial[len(specified):]
        result = tuple(old if abs(new - old) <= 1e-14 else new for old, new in zip(initial, wanted, strict=True))
        moved = replace(view, x_m=result[0], y_m=result[1])
        aggregate = _aggregate(moved, moved.x_m)
        for axis, (old, new) in enumerate(zip(initial, result, strict=True)):
            if new == old:
                continue
            for stream, plan in ((DEFINITION, _definition_positions), (DISPLAY, _display_positions)):
                fields = plan(view, new, axis=axis)
                for offset, value in fields.items():
                    pack_into('<d', buffered[stream], offset, value)
            if before.active == index:
                for stream, start in ((DEFINITION, 2576), (HEADER, 2523)):
                    for slot in (axis, axis + 3, axis + 6):
                        pack_into('<d', buffered[stream], start + before.header_growth + 8 * slot, aggregate[slot])
        final.append(moved)
    changed = {name: bytes(data) for name, data in buffered.items() if data != streams[name]}
    if not changed:
        return payload
    result = codec['rewrite_archive'](archive, changed, relocate=True)
    reopened = {name: item.expanded for name, item in codec['parse_archive'](result).streams.items()}
    require(reopened == streams | changed and inspect(reopened, radius_mm / 1000) == replace(before, views=tuple(final)),
            'The relocated drawing changed a sheet member or failed ownership readback')
    return result
