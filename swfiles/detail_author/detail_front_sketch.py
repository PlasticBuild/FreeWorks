# SPDX-License-Identifier: LGPL-2.1-or-later
"""Extend the authored Front Sketch2 body with the measured crop entities."""

from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isclose, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
HISTORY = run_path(str(HERE / "detail_history.py"))
NODES = run_path(str(HERE / "detail_nodes.py"))
TAG, WIDE = HISTORY["class_tag"], HISTORY["wide"]
require = HISTORY["require"]
SKETCH_NUMERIC_ALIAS = 175
POINTS_START = 187
INHERITED_TAIL = 203
SAVE_STATE = 641
BLANK_SKETCH_SHA = "6bd290fc39fcc2ca73a19e65e2b0ecdc1aba60c7e6f185ad8b40874ba6750c3f"


@dataclass(frozen=True)
class Circle:
    center: tuple[float, float]
    perimeter: tuple[float, float]
    radius: float


A = Circle((.008, 0.0), (.015650438047704284, .0023389736377818987), .008)
B = Circle((-.009, 0.0), (-.0032621714642217872, .001754230228336424), .006)


@dataclass(frozen=True)
class SketchDraft:
    source_start: int
    source_end: int
    result: bytes
    object_delta: int
    reference_slots: tuple[tuple[int, int, int], ...]
    declaration_sites: tuple[tuple[str, int], ...]


def entity_header(key):
    """Serialize the common native point and arc entity header."""
    return pack("<IHHBiif6x3H2xf13xd8x", key, 0xFFFF, 31, 3, -1, -1, -1.0, 5, 1, 1, -1.0, 1.0)


def point(key, location, *, center):
    role, point_index, center_flag = (0, 1, 1) if center else (2, 2, 0)
    return entity_header(key) + pack("<H2dHH4xHi42x", 30, *location, role, point_index, center_flag, -2)


def arc(key, perimeter_key):
    return entity_header(key) + pack("<2H4xdIH4i6x", perimeter_key, perimeter_key, -1.0, 1,
                                      perimeter_key - 1, -2, -2, -2, -2)


def qualify_front(definition, body_at):
    """Resolve measured sketch alias sites using the first declarations on the sheet."""
    owners = NODES["read_front_owners"](definition, body_at)
    start = owners.sketch_body
    end = NODES["only"](definition, WIDE("Plane3"), start, owners.relation_manager)
    region = bytearray(definition[start:end])
    require(len(region) == 661, "Unexpected unpopulated Sketch2 layout")
    normalized = bytearray(region)
    pack_into("<I", normalized, SAVE_STATE, 0)
    require(sha256(normalized).hexdigest() == BLANK_SKETCH_SHA, "Unqualified inherited Sketch2 records")

    only = NODES["only"]
    sheet_sketch = only(definition, WIDE("Sketch1"), body_at, owners.view)
    sketch_tag = TAG("sgSketch")
    declaration = only(definition, sketch_tag, sheet_sketch, owners.view)
    require(declaration == sheet_sketch + SKETCH_NUMERIC_ALIAS, "First sgSketch declaration moved within its owner")
    after = declaration + len(sketch_tag)
    require(definition[after:after + 76] == region[SKETCH_NUMERIC_ALIAS + 2:SKETCH_NUMERIC_ALIAS + 78],
            "The sgSketch declaration and reference have different empty geometry headers")

    comp_tag = TAG("moCompRefPlane_c")
    component = only(definition, comp_tag, after, owners.view)
    require(component == sheet_sketch + 492 + len(sketch_tag) - 2 and
            definition[component + len(comp_tag):component + len(comp_tag) + 8] == region[494:502],
            "The component-plane declaration and reference have different inherited fields")

    plane1 = only(definition, WIDE("Plane1"), body_at, sheet_sketch)
    plane = only(definition, TAG("moRefPlane_c"), body_at, plane1)
    require(plane + len(TAG("moRefPlane_c")) + 2 == plane1 and
            definition[plane1 - 2:plane1] == pack("<H", owners.feature_alias), "The first plane uses a different base alias")
    require(definition[end - 4:end] == pack("<HH", owners.plane_alias, owners.feature_alias),
            "Plane3 does not reuse the measured plane and feature aliases")
    declarations = (("sgSketch", declaration), ("moCompRefPlane_c", component), ("moRefPlane_c", plane))
    return owners, region, end, declarations


def expand_front_sketch(definition, body_at, circles=(A,), *, save_state=None):
    """Construct the 396-byte-per-crop expansion from the original Front region."""
    circles = tuple(circles)
    require(circles in ((A,), (A, B)), "Expected the measured crop A or A+B geometry")
    for circle in circles:
        x, y = circle.center
        px, py = circle.perimeter
        require(all(isfinite(v) for v in (x, y, px, py)) and
                isclose(hypot(px - x, py - y), circle.radius, abs_tol=1e-15, rel_tol=0.0),
                "Measured sketch point and radius disagree")

    owners, source, end, declarations = qualify_front(definition, body_at)
    count = len(circles)
    _, one_history_aliases = HISTORY["creation_records"](1)
    allocated = len(one_history_aliases) * count
    references = []
    for offset, layout in ((175, "H"), (492, "H"), (494, "H"), (587, "I"), (657, "H"), (659, "H")):
        prior, = unpack_from("<" + layout, source, offset)
        pack_into("<" + layout, source, offset, prior + allocated)
        references.append((offset, prior, prior + allocated))
    for offset, increment in ((277, 2 * count), (285, count), (391, 3 * count)):
        prior, = unpack_from("<I", source, offset)
        require(prior == 1, "Invalid empty sketch sequence counter")
        pack_into("<I", source, offset, prior + increment)
    if save_state is not None:
        require(save_state in range(0x67, 0x6F), "Unknown native sketch save-state value")
        pack_into("<I", source, SAVE_STATE, save_state)

    pack_into("<I", source, SKETCH_NUMERIC_ALIAS + 2, 2 * count)
    pack_into("<I", source, POINTS_START + 6, count)
    point_rows = bytearray()
    arc_rows = bytearray()
    for index, circle in enumerate(circles):
        perimeter_key = 2 * index + 1
        point_rows.extend(point(perimeter_key + 1, circle.center, center=True))
        point_rows.extend(point(perimeter_key, circle.perimeter, center=False))
        arc_rows.extend(arc(index + 1, perimeter_key))
    require(len(point_rows) == 284 * count and len(arc_rows) == 112 * count, "Unexpected native sketch row size")
    outer_aliases = pack("<2H", owners.sketch_alias + allocated, owners.feature_alias + allocated)
    result = bytes().join((outer_aliases, source[:POINTS_START], point_rows, source[POINTS_START:INHERITED_TAIL],
                           arc_rows, source[INHERITED_TAIL:]))
    return SketchDraft(owners.sketch_body - 4, end, result, allocated, tuple(references), declarations)
