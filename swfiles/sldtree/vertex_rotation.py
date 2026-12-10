# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the measured CArchive layout with a vertex-bound X rotation."""

from dataclasses import dataclass
from math import degrees, isclose, isfinite, pi
from struct import pack, pack_into, unpack_from

from swfiles.sldtree.archive import read_classes, read_names, read_scalars
from swfiles.sldtree.body_rotation import effective_shift, native_matrix


OWNER = "moMoveCopyBody_c"
DATA = "moMoveCopyBodyData_c"
BODY_MARKER = bytes.fromhex("7dc39425ad49b254") * 2
BODY_STACK = (2, 102, 101, -1, 0, 0)
VERTEX_SURFACES = ((0x810B, 3), (0x810B, 4), (0x8102, 1))
BODY_SURFACES = ((0x810B, 4), (0x8102, 0), (0x810B, 1),
                 (0x8102, 1), (0x810B, 3), None)
CACHED_ORIGIN = (0.0, 0.020, 0.012)
PAD_DEPTH_COPIES = ((0, 1), (71, 1), (397, -1), (421, -1), (559, 1), (583, 1))
MATRIX = 696
SHIFT = 776
PIVOT = 816
ANGLES = 844


@dataclass(frozen=True)
class VertexRotation:
    feature_id: int
    seed_feature_id: int
    vertex_producer_feature_id: int
    vertex_producer_ref: int
    vertex_producer_stamp: int
    native_body_ids: tuple[int, int]
    vertex_surface_ids: tuple[tuple[int, int], ...]
    pivot_mm: tuple[float, float, float]
    backup_m: tuple[float, float, float]
    cached_origin_m: tuple[float, float, float]
    effective_shift_m: tuple[float, float, float]
    rotation_deg: float
    data_offset: int

    def normalized(self):
        return {
            "rotation_axis": (1., 0., 0.),
            "rotation_deg": self.rotation_deg,
            "rotation_pivot_mm": self.pivot_mm,
            "translation_mm": (0., 0., 0.),
            "copy": False,
            "native_body_ids": self.native_body_ids,
            "rotation_vertex": {
                "parent": "Cut-Extrude1",
                "point_mm": self.pivot_mm,
                "native_producer_id": self.vertex_producer_feature_id,
                "native_surface_ids": self.vertex_surface_ids,
                "native_body_id": self.native_body_ids[0],
            },
        }


def close_tuple(observed, expected, tolerance=2e-13):
    return all(isclose(x, y, abs_tol=tolerance, rel_tol=0)
               for x, y in zip(observed, expected, strict=True))


def require(check, detail):
    if not check:
        raise ValueError(detail)


def unit_component(data, at, repeated_body):
    body = bytearray(79)
    pack_into("<H", body, 0, 2)
    pack_into("<II", body, 7, 102, 102 if repeated_body else 0)
    body[43:59] = b"\xff" * 16
    require(data[at:at + 85] == pack("<H", 0x802B) + body + pack("<I", 17000),
            "Unexpected internal single-owner component")


def surface_records(data, at, expected, previous=None):
    for item in expected:
        if item is None:
            require(data[at:at + 2] == b"\0\0", "Expected null seed surface selection")
            at += 2
            continue
        expected_tag, expected_id = item
        tag, prefix, fr, producer, feature, stamp, surface = unpack_from("<4H3I", data, at)
        require((tag, prefix, fr, producer, feature, surface) ==
                (expected_tag, 0, 0x8104, 328, 34, expected_id) and stamp != 0,
                "Unexpected Pad surface identity in native vertex binding")
        signature = (producer, feature, stamp)
        require(previous is None or previous == signature, "Rotation selection producer disagrees")
        previous = signature
        at += 20
        if tag == 0x8102:
            require(data[at:at + 4] == bytes(4), "Unexpected end-face selector")
            at += 4
    return at, previous


def pad_depth(history, names, scalars):
    # The same six copies qualify the editable blind Pad in native_body_mirror.
    labels = {name.offset: name.value for name in names}
    drive, = [scalar for scalar in scalars if scalar.object_id == 29 and labels.get(scalar.name_offset) == "D1"]
    pad, sketch = [name.offset for name in names if name.object_id in (34, 35)]
    require(isfinite(drive.value) and drive.value > 1e-7 and pad < drive.offset < sketch
            and all(drive.offset + offset + 8 <= sketch
                    and unpack_from("<d", history, drive.offset + offset) == (sign * drive.value,)
                    for offset, sign in PAD_DEPTH_COPIES), "Unexpected driving Pad depth history")
    return drive.value


def decode_vertex_rotation(history):
    """Decode this observed shape only, after live seed geometry has been matched."""
    try:
        return _decode(history)
    except ValueError:
        return None


def _decode(history):
    classes = read_classes(history)
    start, = [offset for offset, kind in classes if kind == DATA]
    feature, = [offset for offset, kind in classes if kind == OWNER]
    require(start - feature == 337 and len(history) - start == 1299,
            "Expected the measured terminal vertex-bound Move/Copy layout")
    require([(offset - start, kind) for offset, kind in classes if offset >= start] == [
        (0, DATA), (26, "moPointRef_w"), (44, "moCompVertex_c"), (150, "moVertexRef_c"),
        (1078, "moMatrixIndexHelper_c"), (1107, "suUIntArray"),
    ], "Unexpected CArchive declarations in vertex-bound Move/Copy")
    names = read_names(history)
    label, = [name for name in names if name.offset == feature + 6 + len(OWNER)]
    require(label.object_id == 43 and label.value == "Control-move", "Expected the vertex-bound feature owner")
    upstream = {name.object_id: name.value for name in names if name.offset < feature}
    require([upstream.get(index) for index in (26, 34, 35, 42)] ==
            ["Sketch1", "Boss-Extrude1", "Sketch2", "Cut-Extrude1"],
            "Expected the measured Sketch, Pad, Sketch and Cut lineage")
    scalars = read_scalars(history, names)
    require(not any(scalar.offset >= start for scalar in scalars),
            "Unexpected post-feature driving scalar in the vertex-bound record")
    pivot = (*CACHED_ORIGIN[:2], pad_depth(history, names, scalars))

    data = memoryview(history)[start:]
    unit_component(data, 64, repeated_body=False)
    require(data[149] == 0 and unpack_from("<8sIII16sH", data, 169) ==
            (b"\xff" * 8, 3, 0x200, 0, BODY_MARKER, 0), "Unexpected primary vertex selection header")
    stop, producer = surface_records(data, 207, VERTEX_SURFACES)
    require(stop == 271 and unpack_from("<QI2I", data, stop) == (0, 17000, 0, 1),
            "Unexpected native vertex point trailer")
    require(history[:feature].count(bytes(data[207:227])) >= 1,
            "The exact vertex surface identity is absent from upstream history")
    backup = unpack_from("<3d", data, 291)
    require(close_tuple(backup, pivot) and unpack_from("<i3d", data, 373) == (-1, *backup),
            "The selected vertex coordinate records disagree with the editable Pad top")

    require(unpack_from("<HH", data, 413) == (1, 0x8142), "Expected one selected seed body")
    unit_component(data, 417, repeated_body=True)
    require(unpack_from("<HIII", data, 502) == (0x8100, 1, 0, len(BODY_SURFACES))
            and unpack_from("<I", data, 516) == (0x200,)
            and unpack_from("<I", data, 520)[0] > 0
            and data[524:542] == BODY_MARKER + bytes(2), "Unexpected selected seed body surface header")
    stop, _ = surface_records(data, 542, BODY_SURFACES, producer)
    require(stop == 652 and unpack_from("<QII", data, stop) == (0, 17000, 0)
            and data[668:672] == bytes(4), "Unexpected seed body surface trailer")
    require(unpack_from("<IIIiII", data, 672) == BODY_STACK and unpack_from("<H", data, 1138) == (0x8142,),
            "Unexpected current and previous body stack")
    unit_component(data, 1140, repeated_body=True)
    require(unpack_from("<HIIIiII", data, 1225) == (0x0184, *BODY_STACK),
            "Unexpected repeated native body stack")

    cached_origin = unpack_from("<3d", data, PIVOT)
    angle, y, z = unpack_from("<3d", data, ANGLES)
    require(cached_origin == CACHED_ORIGIN and isfinite(angle) and 0 < angle <= pi and y == z == 0
            and unpack_from("<3d", data, 868) == (0, 0, 0), "Expected a single positive-X rotation with zero translation")
    require(data[768:776] == bytes(8) and unpack_from("<2d", data, 800) == (1, 0)
            and data[840:844] == bytes(4), "Unexpected rigid transform framing")
    columns = unpack_from("<9d", data, MATRIX)
    shift = unpack_from("<3d", data, SHIFT)
    require(close_tuple(columns, native_matrix(0, angle))
            and close_tuple(shift, effective_shift(columns, pivot)),
            "Stored matrix or effective pivot shift disagrees with the selected vertex")
    producer_ref, producer_feature, producer_stamp = producer
    return VertexRotation(43, 42, producer_feature, producer_ref, producer_stamp, (102, 101),
                          VERTEX_SURFACES, tuple(value * 1000 for value in pivot), backup, cached_origin, shift,
                          degrees(angle), start)
