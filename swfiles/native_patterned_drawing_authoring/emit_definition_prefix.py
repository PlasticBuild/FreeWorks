# SPDX-License-Identifier: LGPL-2.1-or-later
"""Typed A4 Front drawing definition through the absolute-view owner.

The caller supplies the shared Front field writer and a validated envelope Book.
This module does not load an existing drawing or emit the RD1 class declaration.
"""

from dataclasses import dataclass
from math import hypot
from pathlib import PureWindowsPath
from struct import pack, pack_into


@dataclass(frozen=True)
class DrawingIdentity:
    title: str
    initial_title: str | None = None
    authors: tuple[str, str] = ("FWAuth", "FreeWorks")
    created: int = 0x6AD70B25
    view_created: int = 0x6B0C074E
    model_created: int = 0x6B0A7E28
    model_saved: int = 0x6B0C0073
    drawing_saved: int = 0x6B0C074E
    # The first stored model attribute and the post-reference update counter.
    model_saved_flag: int = 0
    reference_updates: int = 0
    # The post-Save3 witnesses carry these extra small scalar values.
    saved_sheet_value: float = 0.
    plane_support_word: int = 0x6D


def _text(label):
    if (not label or not label.isprintable() or len(label.encode("utf-16-le")) > 508):
        raise ValueError("Expected a counted native drawing text field")


def _declaration(name):
    return pack("<3H", 0xFFFF, 1, len(name)) + name.encode("ascii")


def _typed_front(front):
    """Get the shared named CArchive structures with their original width slots."""
    slots = front["SPEC"]["TEXT"]["Contents/Definition"]
    size, fields = front["RECORDS"]["Contents/Definition"]
    fixed = front["EMIT"](size, fields, strings={key: " " * width for _, key, width in slots})
    markers = (
        (53, "moHeader_c"), (1109, "moExtObjectList_c"),
        (2172, "moNodeName_c"), (2276, "moUnitsTable_c"), (5247, "moDrSheet"),
        (5326, "moRefPlane_c"), (5659, "moAbsoluteRefPlnData_c"),
        (5832, "moProfileFeature_c"), (6033, "sgSketch"), (6362, "moCompRefPlane_c"),
        (6547, "moDetailFolder_c"), (8935, "moAbsoluteView"),
    )
    if not all(fixed.startswith(_declaration(name), offset) for offset, name in markers):
        raise ValueError("The measured typed A4 Front structure has changed")
    return fixed


def _journal(wide, book, identity):
    entries = (
        (0, identity.initial_title or identity.title), (1, "Annotations"),
        (2, "Design Binder"), (3, "Comments"), (4, book.sheet), (5, "Plane1"),
        (6, "Sketch1"), (7, "Detail Folder1"), (8, "Markups"),
        (10, "Detail Folder2"), (11, book.view), (12, "Plane2"),
        (13, "Sketch2"), (14, "Plane3"), (15, "Sketch3"),
    )
    result = bytearray(pack("<HH", 0x8005, 1) + wide(""))
    result += _declaration("suObList") + pack("<H", len(entries))
    result += _declaration("moLogs_c") + pack("<H", 1) + _declaration("moStamp_c")
    result += pack("<HI", 0, 0)
    for index, (object_id, name) in enumerate(entries):
        after_view = object_id >= 8
        if index:
            result += pack("<4HI", 0x800A, 1, 0x800C, 0, int(after_view))
        result += pack("<I", identity.view_created if after_view else identity.created)
        result += wide("Created") + pack("<I", object_id) + wide(name)
    return result


def front_header_summary(view_xy_m, outer_m):
    view_x, view_y = view_xy_m
    margin = .0042
    half_width = outer_m + margin
    # The original default view stores the Y center one ulp above .102.
    center_y = .10200000000000001 if view_xy_m == (.140, .102) else view_y
    return (view_x, center_y, 0., view_x + outer_m + margin, view_y + outer_m + margin, 0.,
            view_x - outer_m - margin, view_y - outer_m - margin, 0., hypot(half_width, half_width))


def _header(fixed, wide, book, identity, *, model_path, drawing_path, outer_m, view_xy_m):
    # Keep the A4 drawing and header class declarations. The two CStringArray
    # values precede the generated journal, whose entries define object IDs.
    result = bytearray(fixed[:94] + pack("<H", len(identity.authors)))
    for author in identity.authors:
        result += wide(author)
    result += _journal(wide, book, identity)
    result += pack("<II", identity.created + 1, 17)
    result += _declaration("moExtObjectList_c") + pack("<H", 1)
    result += _declaration("moExtObject_c") + _declaration("moCStringHandle_c")
    result += wide(model_path) + pack("<H", 0x802E) + wide(PureWindowsPath(book.model_leaf).stem)

    # Model metadata between the owned title and the drawing's path.
    model = bytearray(fixed[1504:1569])
    for offset, fmt, value in (
        (3, "I", identity.model_created), (20, "B", identity.model_saved_flag),
        (21, "I", identity.model_saved), (49, "I", identity.model_saved),
        (61, "H", 0x802C), (63, "H", 0x802E),
    ):
        pack_into("<" + fmt, model, offset, value)
    result += model + wide(drawing_path) + pack("<H", 0x802E) + wide(identity.title)

    # Reuse the sheet summary frame from the typed Front writer. The three
    # paper-space vectors are view center, positive corner and negative corner.
    drawing = bytearray(fixed[1889:2172])
    for offset, stamp in ((3, identity.created), (21, identity.drawing_saved),
                          (69, identity.created), (95, identity.created)):
        pack_into("<I", drawing, offset, stamp)
    pack_into("<10dI", drawing, 115, *front_header_summary(view_xy_m, outer_m), identity.reference_updates)
    return result + drawing


def _sheet_support(fixed, wide, book, identity):
    node = fixed[2172:2190] + wide(identity.title) + fixed[2250:2276]
    units = bytearray(fixed[2276:5247])
    pack_into("<dH", units, 95, identity.saved_sheet_value, 0)
    pack_into("<H", units, 111, 0x8039)
    for offset in (1763, 1957, 2146, 2352, 2580, 2780):
        pack_into("<H", units, offset, 0x8035)
    for offset in (2100, 2725, 2945):
        pack_into("<II", units, offset, 0x01DD7FF1, 0xBDE61562)

    sheet = bytearray(fixed[5247:5264] + wide(book.sheet) + fixed[5298:5326])
    pack_into("<H", sheet, 15, 0x8035)
    support = bytearray(fixed[5326:6547])
    for offset in (18, 5832 - 5326 + 24):
        pack_into("<H", support, offset, 0x8035)
    plane = 6362 - 5326
    pack_into("<d", support, 5659 - 5326 + 101, 1 / book.sheet_scale)
    pack_into("<H", support, plane + 22, 0x805C)
    pack_into("<H", support, plane + 115, 0x76)
    pack_into("<d", support, plane + 146, 1 / book.sheet_scale)
    pack_into("<I", support, plane + 169, identity.plane_support_word)
    return node + units + sheet + support


def _view_owners(fixed, wide, book):
    # The plain cylinder recipe has a sheet note here. This measured drawing
    # has zero annotations in Detail Folder1, and an RD1 in the model view.
    folder = bytearray(fixed[6547:6547 + 199])
    pack_into("<H", folder, 22, 0x8035)
    folder += bytes(61) + pack("<d", 1.) + bytes(43)

    view = bytearray(fixed[8935:8935 + 277])
    pack_into("<H", view, 22, 0x8035)
    pack_into("<HH", view, 82, 0x8084, 0x8035)
    pack_into("<II", view, 243, 0x01DD7FF1, 0xBDFC7E54)
    pack_into("<H", view, 275, 1)
    return folder + view[:24] + wide(book.view) + view[54:]


def _emit(front, book, identity, *, model_path, drawing_path, outer_m=.0555, view_xy_m=(.140, .102)):
    book.validate()
    for label in (identity.title, identity.initial_title or identity.title, *identity.authors):
        _text(label)
    if len(identity.authors) != 2 or any(
        not 0 < value < 0xFFFFFFFF for value in (identity.created, identity.view_created,
                                                identity.model_created, identity.model_saved,
                                                identity.drawing_saved)
    ):
        raise ValueError("Expected two authors and nonzero drawing creation/save stamps")
    if (identity.model_saved_flag not in (0, 8) or identity.reference_updates not in (0, 1, 2)
            or (identity.saved_sheet_value, identity.plane_support_word) not in
            ((0., 0x6D), (.34, 0x73))):
        raise ValueError("Unmeasured native drawing version of the shared A4 support")
    fixed, wide = _typed_front(front), front["WIDE"]
    return bytes(_header(fixed, wide, book, identity, model_path=model_path, drawing_path=drawing_path,
                         outer_m=outer_m, view_xy_m=view_xy_m)
                 + _sheet_support(fixed, wide, book, identity) + _view_owners(fixed, wide, book))


def emit_definition_prefix(front, book, *, identity=None, outer_m=.0555, view_xy_m=(.140, .102)):
    """Emit a drawing prefix with one relative model leaf and no drawing path."""
    identity = identity or DrawingIdentity(PureWindowsPath(book.drawing_leaf).stem)
    return _emit(front, book, identity, model_path=book.model_leaf, drawing_path="",
                 outer_m=outer_m, view_xy_m=view_xy_m)
