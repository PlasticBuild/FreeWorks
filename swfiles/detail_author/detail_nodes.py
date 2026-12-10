# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compose individually qualified Detail nodes before the full body is linked."""

from dataclasses import dataclass
from math import inf, isclose, nextafter
from pathlib import Path
from runpy import run_path
from struct import pack, unpack_from


HISTORY = run_path(str(Path(__file__).with_name("detail_history.py")))
TAG, WIDE = HISTORY["class_tag"], HISTORY["wide"]
MODEL = HISTORY["MODEL"]
FRONT_CENTER = (.12275, .081625)
CHILD_CENTER = (.18921528239130653, .0816565621153457)
SKETCH_CENTER = (.008, 0.0, 0.0)
SKETCH_RADIUS = .008


@dataclass(frozen=True)
class FrontOwners:
    view: int
    relation_manager: int
    sketch_plane: int
    plane_body: int
    sketch_body: int
    feature_alias: int
    plane_alias: int
    sketch_alias: int
    component_identity_alias: int


def require(condition, message):
    if not condition:
        raise ValueError(message)


def only(data, needle, start=0, end=None):
    if end is None:
        end = len(data)
    require(data.count(needle, start, end) == 1, "The measured native body owner must be unique")
    return data.index(needle, start, end)


def read_front_owners(definition, body_at):
    require(definition.count(TAG("moDetailCircle_c")) == 0 and definition.count(TAG("moDetailView")) == 0,
            "Expected a Front-only Definition body")
    view = only(definition, TAG("moAbsoluteView"), body_at)
    manager = only(definition, TAG("moRelMgr_c"), view)
    sketch_plane = only(definition, TAG("moDrawingRefPlnData_c"), view, manager)
    actual_center = unpack_from("<2d", definition, sketch_plane + 27)
    require(all(isclose(a, b, abs_tol=1e-12, rel_tol=0) for a, b in zip(actual_center, FRONT_CENTER, strict=True)),
            "Unexpected Front sketch plane center")
    plane_body = only(definition, WIDE("Plane2"), view, sketch_plane)
    sketch_body = only(definition, WIDE("Sketch2"), sketch_plane, manager)
    plane_alias, feature_alias = unpack_from("<HH", definition, plane_body - 4)
    sketch_alias, sketch_feature = unpack_from("<HH", definition, sketch_body - 4)
    require((plane_alias, feature_alias, sketch_alias, sketch_feature) == (0x8076, 0x8036, 0x807B, 0x8036),
            "Unexpected Front feature alias map")
    require(unpack_from("<I", definition, plane_body + len(WIDE("Plane2")) + 8)[0] == 12 and
            unpack_from("<I", definition, sketch_body + len(WIDE("Sketch2")) + 8)[0] == 13,
            "Unexpected Front feature identity")
    model_alias = definition.index(WIDE(MODEL + "-1"), view, sketch_plane)
    component_id, component_identity_alias = unpack_from("<IH", definition, model_alias - 6)
    require(component_id == 9 and component_identity_alias == 0x802F,
            "Unexpected Front model component identity")
    return FrontOwners(view, manager, sketch_plane, plane_body, sketch_body, feature_alias,
                       plane_alias, sketch_alias, component_identity_alias)


def feature_identity(alias, name, number, *, flags=0x40):
    """Serialize the measured common drawing feature identity prefix."""
    return pack("<H", alias) + WIDE(name) + pack("<7xBI4x", flags, number) + WIDE("")


def crop_geometry():
    """Encode the six parent-local doubles from the measured circular profile."""
    perimeter = (SKETCH_CENTER[0], nextafter(SKETCH_RADIUS, inf), 0.0)
    return pack("<6d", *SKETCH_CENTER, *perimeter)


def emit_nodes(front, creation_stamp):
    """Emit discrete node prefixes and operands. This does not link the full body."""
    rows, history_aliases = HISTORY["creation_records"](creation_stamp)
    require(len(rows) == 428, "Unexpected history layout")
    history_shift = len(history_aliases)
    feature = front.feature_alias + history_shift
    plane = front.plane_alias + history_shift
    sketch = front.sketch_alias + history_shift
    component = front.component_identity_alias + history_shift
    return {
        "parent-crop-identity.bin": TAG("moDetailCircle_c") + feature_identity(feature, "Detail Circle1", 18),
        "parent-crop-arc.bin": TAG("sgArcHandle") + pack("<HiI", 0, -1, 0) + crop_geometry(),
        "parent-sketch-center.bin": pack("<2d", *SKETCH_CENTER[:2]),
        "parent-sketch-perimeter.bin": pack("<2d", .015650438047704284, .0023389736377818987),
        "child-view-identity.bin": TAG("moDetailView") + pack("<H", 0) + feature_identity(feature, "Drawing View1", 19),
        "child-view-transform.bin": pack("<4d", *CHILD_CENTER, -.03, 4.0),
        "child-crop-link.bin": pack("<II", 18, creation_stamp),
        "child-model-identity.bin": pack("<IH", 16, component) + WIDE(MODEL + "-2"),
        "child-plane4-identity.bin": pack("<H", plane) + feature_identity(feature, "Plane4", 20, flags=0xC0),
        "child-sketch4-identity.bin": pack("<H", sketch) + feature_identity(feature, "Sketch4", 21, flags=0xC0),
        "child-plane5-identity.bin": pack("<H", plane) + feature_identity(feature, "Plane5", 22, flags=0xC0),
        "child-sketch5-identity.bin": pack("<H", sketch) + feature_identity(feature, "Sketch5", 23, flags=0xC0),
    }
