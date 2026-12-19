# SPDX-License-Identifier: LGPL-2.1-or-later
"""Conservative sketch support-plane frames from ResolvedFeatures bytes.

The guarded compact layouts and binding rules are ported from cadmpeg
(Apache-2.0), especially ``compact_reference_planes.rs``,
``curves.rs::lane_sketch_plane_frames``, ``reference_geometry.rs`` and
``sketch_supports.rs``.  Native origins are metres; public origins are mm.

A frame is emitted only for complete native evidence.  Feature names, display
names, filenames and sketch geometry never select a plane.  Unresolved and
ambiguous supports stay absent.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
import struct

from .archive import read_classes, read_scalars
from .model import NameRecord, error as diagnostic

__all__ = ["read_sketch_frames"]

_CLASS_NAME = b"moCompRefPlane_c"
_DECLARED_LEN = 67
_COMPONENT_LEN = 138
_SENTINEL = b"\0\0\0\xff\xff\xff\xff"
_EPS_FRAME = 1.0e-9
_EPS_COPLANAR = 1.0e-8
_SENTINEL32 = 0xFFFFFFFF

_Vector = tuple[float, float, float]


@dataclass(frozen=True)
class _Frame:
    origin: _Vector
    normal: _Vector
    u_axis: _Vector
    principal: str | None = None


_FRONT = _Frame((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), "Front")
_TOP = _Frame((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0), "Top")
_RIGHT = _Frame((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, -1.0), "Right")


@dataclass(frozen=True)
class _Declared:
    offset: int
    source: int
    front: bool


@dataclass(frozen=True)
class _Component:
    offset: int
    source: int


@dataclass(frozen=True)
class _PrincipalComponent:
    offset: int
    source: int
    frame: _Frame


@dataclass(frozen=True)
class _ComponentFrame:
    offset: int
    source: int
    frame: _Frame


@dataclass(frozen=True)
class _FaceFrame:
    offset: int
    end: int
    frame: _Frame


@dataclass(frozen=True)
class _InverseFrame:
    offset: int
    end: int
    frame: _Frame


@dataclass(frozen=True)
class _PlaneDataFrame:
    offset: int
    end: int
    frame: _Frame


def _u16(payload: bytes, offset: int) -> int:
    return struct.unpack_from("<H", payload, offset)[0]


def _u32(payload: bytes, offset: int) -> int:
    return struct.unpack_from("<I", payload, offset)[0]


def _f64(payload: bytes, offset: int) -> float:
    return struct.unpack_from("<d", payload, offset)[0]


def _dot(left: _Vector, right: _Vector) -> float:
    return sum(a * b for a, b in zip(left, right))


def _cross(left: _Vector, right: _Vector) -> _Vector:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _norm(vector: _Vector) -> float:
    return math.sqrt(_dot(vector, vector))


def _subtract(left: _Vector, right: _Vector) -> _Vector:
    return tuple(a - b for a, b in zip(left, right))


def _rotation(frame: _Frame) -> list[float]:
    """Public row-major transform: sketch U, V and N are consecutive rows."""

    u = frame.u_axis
    v = _cross(frame.normal, u)
    n = frame.normal
    return [*u, *v, *n]


def _stored_rotation(frame: _Frame) -> list[float]:
    """Native principal-plane matrices store U, V and N by column."""

    u = frame.u_axis
    v = _cross(frame.normal, u)
    n = frame.normal
    return [
        u[0], v[0], n[0],
        u[1], v[1], n[1],
        u[2], v[2], n[2],
    ]



def _own_plane_record_wins() -> bool:
    """sketchown r1: a sketch that borrows its plane from the record before it ("Context" route, no plane
    component of its own) but carries one plane record of its own that disagrees is placed on its own record.
    Switch: User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles OwnSketchPlaneRecord (default True),
    env FW_OWN_SKETCH_PLANE=0 turns it off."""
    env = os.environ.get("FW_OWN_SKETCH_PLANE")
    if env is not None:
        return env not in ("0", "false", "False", "")
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "OwnSketchPlaneRecord", True)
    except Exception:
        return True


def _to_model(frame: _Frame) -> dict:
    return {
        "rotation": _rotation(frame),
        "origin": list(frame.origin),
        "scale": 1.0,
    }


def _declared_record(record: bytes) -> tuple[int, bool] | None:
    identity = _u32(record, 0)
    legacy_source = _u16(record, 10)
    trailer = record[47:63]
    common = (
        record[12:39] == b"\0" * 27
        and record[39:47] == struct.pack("<d", 1.0)
        and trailer[:3] == b"\0" * 3
        and 2 <= trailer[3] <= 4
        and trailer[4:7] == b"\0" * 3
        and trailer[7] in (0xF9, 0xFB, 0xFF)
        and trailer[8:11] == b"\xff" * 3
        and trailer[11:15] == b"\0" * 4
        and trailer[15] >= 0x65
    )
    if not common:
        return None
    legacy = record[4:10] == b"\0" * 6 and legacy_source != 0
    if identity != 0 and not legacy and record[8:12] == b"\0\0\3\0":
        return identity, True
    if identity not in (0, _SENTINEL32) and legacy:
        return legacy_source, False
    return None


def _component_header(record: bytes) -> int | None:
    source = _u32(record, 0)
    if (
        source == 0
        or record[14] != 1
        or record[122:126] != struct.pack("<I", 4)
        or record[126:130] != b"\xff" * 4
    ):
        return None
    return source


def _basis(record: bytes) -> tuple[_Vector, _Vector, _Vector]:
    values = tuple(_f64(record, 15 + index * 8) for index in range(9))
    if not all(math.isfinite(value) for value in values):
        return ((math.nan,) * 3,) * 3
    return values[0:3], values[3:6], values[6:9]


def _component_reference(record: bytes) -> int | None:
    source = _component_header(record)
    if source is None or record[8:14] != b"\0" * 6:
        return None
    basis = _basis(record)
    if not all(abs(_norm(vector) - 1.0) <= _EPS_FRAME for vector in basis):
        return None
    if any(abs(_dot(basis[i], basis[j])) > _EPS_FRAME for i, j in ((0, 1), (0, 2), (1, 2))):
        return None
    return source


def _component_frame(record: bytes) -> _Frame | None:
    if (
        _component_header(record) is None
        or record[8:14] != b"\0" * 6
        or record[119:122] != b"\0" * 3
        or _f64(record, 111) != 1.0
    ):
        return None
    u_axis, v_axis, normal = _basis(record)
    expected = _cross(u_axis, v_axis)
    if any(abs(_norm(vector) - 1.0) > _EPS_FRAME for vector in (u_axis, v_axis, normal)):
        return None
    if any(abs(a - b) > _EPS_FRAME for a, b in zip(expected, normal)):
        return None
    native_origin = tuple(_f64(record, 87 + index * 8) for index in range(3))
    origin = tuple(value * 1000.0 for value in native_origin)
    if not all(math.isfinite(value) for value in origin):
        return None
    return _Frame(origin, normal, u_axis)


def _principal_component(record: bytes) -> tuple[int, _Frame] | None:
    source = _u32(record, 0)
    selector = _u32(record, 10)
    if (
        source == 0
        or selector not in (1, 2)
        or record[8:10] != b"\0" * 2
        or record[14] != 1
        or record[119:122] != b"\0" * 3
        or _u32(record, 122) not in (2, 3, 4)
        or _u32(record, 126) != _SENTINEL32
    ):
        return None
    frame = _TOP if selector == 2 else _RIGHT
    expected = _stored_rotation(frame) + [0.0, 0.0, 0.0, 1.0]
    if any(_f64(record, 15 + index * 8) != value for index, value in enumerate(expected)):
        return None
    return source, frame


def _fixed_face_frame(record: bytes) -> _Frame | None:
    """Read cadmpeg's 97-byte ``moFaceRefPlnData_c`` fixed frame."""

    if len(record) != 97 or record[48] != 1:
        return None
    native_origin = tuple(_f64(record, index * 8) for index in range(3))
    normal = tuple(_f64(record, 24 + index * 8) for index in range(3))
    u_axis = tuple(_f64(record, 49 + index * 8) for index in range(3))
    v_axis = tuple(_f64(record, 73 + index * 8) for index in range(3))
    origin = tuple(value * 1000.0 for value in native_origin)
    if not all(math.isfinite(value) for value in origin + normal + u_axis + v_axis):
        return None
    if any(abs(_norm(vector) - 1.0) > _EPS_FRAME for vector in (normal, u_axis, v_axis)):
        return None
    if any(
        abs(_dot(left, right)) > _EPS_FRAME
        for left, right in ((normal, u_axis), (normal, v_axis), (u_axis, v_axis))
    ):
        return None
    return _Frame(origin, normal, u_axis)


def _face_sketch_frame(record: bytes) -> _Frame | None:
    """The fixed face frame as a sketch frame: the stored V and normal, with U = V x N.

    The face record can store its U against the sketch axes (U x V = -N, piston female
    Sketch2, SOLIDWORKS 2010); the sketch keeps the stored V and normal.
    """

    frame = _fixed_face_frame(record)
    if frame is None:
        return None
    v_axis = tuple(_f64(record, 73 + index * 8) for index in range(3))
    return _Frame(frame.origin, frame.normal, _cross(v_axis, frame.normal))


def _inverse_component_frame(record: bytes) -> _Frame | None:
    """Read a 122-byte inverse sketch transform with ``origin = -M*t``."""

    if (
        len(record) != 122
        or record[:14] != b"\0" * 14
        or record[14] != 1
        or record[119] != 0
        or _u16(record, 120) != 1
    ):
        return None
    return _inverse_transform(record[15:119])


def _inverse_transform(record: bytes) -> _Frame | None:
    """Decode an orthonormal model-to-sketch transform at native metre scale."""

    if len(record) != 104 or _f64(record, 96) != 1.0:
        return None
    values = struct.unpack_from("<12d", record)
    if not all(math.isfinite(value) for value in values):
        return None
    row_x, row_y, row_z, translation = values[0:3], values[3:6], values[6:9], values[9:12]
    u_axis = (row_x[0], row_y[0], row_z[0])
    v_axis = (row_x[1], row_y[1], row_z[1])
    normal = (row_x[2], row_y[2], row_z[2])
    expected = _cross(u_axis, v_axis)
    if any(abs(_norm(vector) - 1.0) > _EPS_FRAME for vector in (u_axis, v_axis, normal)):
        return None
    if any(
        abs(_dot(left, right)) > _EPS_FRAME
        for left, right in ((u_axis, v_axis), (u_axis, normal), (v_axis, normal))
    ):
        return None
    if any(abs(left - right) > _EPS_FRAME for left, right in zip(expected, normal)):
        return None
    origin = tuple(
        -1000.0 * (u_axis[index] * translation[0] + v_axis[index] * translation[1] + normal[index] * translation[2])
        for index in range(3)
    )
    if not all(math.isfinite(value) for value in origin):
        return None
    return _Frame(origin, normal, u_axis)


def _profile_tail_transform(payload, owner, next_owner, declarations, face_index, plane_data_index):
    """Read the legacy profile's terminal transform and corroborate its support."""

    start = owner.offset
    end = next_owner.offset
    trailer = start + 6 + len(owner.value.encode("utf-16-le", errors="surrogatepass"))
    if payload[trailer:trailer + 16] != struct.pack("<4x4sI4x", b"\x0e\0\0\xc0", owner.object_id):
        return None
    if end in declarations:
        boundary = end - 6 - len(declarations[end])
    elif end >= 2 and 0x8000 <= _u16(payload, end - 2) < 0xFFFF:
        boundary = end - 2
    else:
        return None
    transform = boundary - 135
    if transform - 20 < trailer + 16:
        return None
    suffix = payload[transform + 104:boundary]
    if (
        suffix[:3] != b"\0" * 3
        or _u32(suffix, 3) not in (3, 4)
        or suffix[7:15] != b"\xff" * 4 + b"\0" * 4
        or not 0x80 <= _u32(suffix, 15) <= 0xFF
        or _u32(suffix, 19) not in (1, 3, 4, 11)
        or suffix[23:] != b"\0" * 8
    ):
        return None
    frame = _inverse_transform(payload[transform:transform + 104])
    if frame is None:
        return None
    prefix = payload[transform - 20:transform]
    if prefix[-17:] == b"\x01" + b"\0" * 15 + b"\x01":
        # Some streams reuse the declared face-plane type through an archive
        # token. Its frame and the terminal inverse transform must agree.
        supports = face_index._in_range(start, end) + plane_data_index._in_range(
            plane_data_index.fixed, start, end
        )
        if supports and all(
            _norm(_subtract(support.frame.origin, frame.origin)) <= _EPS_COPLANAR
            and _dot(support.frame.normal, frame.normal) >= 1.0 - _EPS_FRAME
            for support in supports
        ):
            return frame, None
    if (
        prefix[:5] == b"\0\xa0\x41\0\0"
        and prefix[13:15] == b"\0\0"
        and prefix[17:] == b"\0\0\x01"
        and _u32(prefix, 9) != 0
    ):
        source = _u32(prefix, 5)
        principal = _u16(prefix, 15)
        support = {(2, 2): _TOP, (3, 1): _RIGHT, (4, 1): _RIGHT}.get((source, principal))
        if support is not None and _coplanar(support, frame):
            return frame, support.principal
    return None


class _InversePlaneIndex:
    def __init__(self, payload: bytes):
        self.records: list[_InverseFrame] = []
        prefix = b"\0" * 14 + b"\x01"
        cursor = 0
        while True:
            offset = payload.find(prefix, cursor)
            if offset < 0:
                break
            cursor = offset + 1
            end = offset + 122
            if end > len(payload):
                continue
            frame = _inverse_component_frame(payload[offset:end])
            if frame is not None:
                self.records.append(_InverseFrame(offset, end, frame))

    def _in_range(self, start: int, end: int):
        return [
            record for record in self.records
            if start <= record.offset and record.end <= end
        ]

    def unique(self, start: int, end: int) -> _Frame | None:
        return _unique(self._in_range(start, end), lambda record: record.frame)

    def has_records(self, start: int, end: int) -> bool:
        return bool(self._in_range(start, end))


def _minimal_plane_data(record: bytes) -> _Frame | None:
    if (
        len(record) != 81
        or record[48] != 0
        or record[79] != 0xF0
        or _f64(record, 73) != 1.0
    ):
        return None
    native_origin = tuple(_f64(record, index * 8) for index in range(3))
    normal = tuple(_f64(record, 24 + index * 8) for index in range(3))
    translation = tuple(_f64(record, 49 + index * 8) for index in range(3))
    origin = tuple(value * 1000.0 for value in native_origin)
    if not all(math.isfinite(value) for value in origin + normal + translation):
        return None
    if normal != (0.0, 0.0, 1.0):
        return None
    if any(struct.pack("<d", -value) != struct.pack("<d", translated) for value, translated in zip(native_origin, translation)):
        return None
    return _Frame(origin, (0.0, 0.0, 1.0), (1.0, 0.0, 0.0))


_EIGHT_F64 = struct.Struct("<8d").unpack_from   # (speed r1) origin, normal x/y, u axis read in one call
_TWO_F64 = struct.Struct("<2d").unpack_from


def _compact_plane_data(record: bytes) -> list[_Frame]:
    if len(record) != 82 or record[64] != 0 or record[81] != 0:
        return []
    o0, o1, o2, n0, n1, u0, u1, u2 = _EIGHT_F64(record, 0)
    # (speed r1) the two cheapest tests below, done before any tuple is built; they are repeated as before
    if not 0.5 <= max(abs(u0), abs(u1), abs(u2)) <= 2.0:
        return []
    native_origin = (o0, o1, o2)
    origin = (o0 * 1000.0, o1 * 1000.0, o2 * 1000.0)
    normal_xy = (n0, n1)
    u_axis = (u0, u1, u2)
    v_xy = _TWO_F64(record, 65)
    if not all(math.isfinite(value) for value in origin + normal_xy + u_axis + v_xy):
        return []
    if max(abs(normal_xy[0]), abs(normal_xy[1])) > 1.0 + 1.0e-6:
        return []
    if not 0.5 <= max(abs(value) for value in u_axis) <= 2.0:
        return []
    if abs(_norm(u_axis) - 1.0) > _EPS_FRAME:
        return []
    remaining = 1.0 - v_xy[0] * v_xy[0] - v_xy[1] * v_xy[1]
    if remaining < -_EPS_FRAME:
        return []
    omitted = math.sqrt(max(0.0, remaining))
    frames = []
    for v_z in (omitted, -omitted):
        v_axis = (v_xy[0], v_xy[1], v_z)
        normal = _cross(u_axis, v_axis)
        if abs(_dot(u_axis, v_axis)) > _EPS_FRAME:
            continue
        if abs(_norm(normal) - 1.0) > _EPS_FRAME:
            continue
        if abs(normal[0] - normal_xy[0]) > _EPS_FRAME or abs(normal[1] - normal_xy[1]) > _EPS_FRAME:
            continue
        frames.append(_Frame(origin, normal, u_axis))
    return frames


def _same_orientation(left: _Frame, right: _Frame) -> bool:
    return all(
        abs(a - b) <= _EPS_FRAME
        for left_vector, right_vector in ((left.normal, right.normal), (left.u_axis, right.u_axis))
        for a, b in zip(left_vector, right_vector)
    )


class _PlaneDataIndex:
    def __init__(self, payload: bytes, classes: list[tuple[int, str]]):
        declared = {
            offset + 6 + len(class_name)
            for offset, class_name in classes
            if class_name == "moFaceRefPlnData_c"
        }
        self.minimal: list[_PlaneDataFrame] = []
        self.fixed: list[_PlaneDataFrame] = []
        self.compact: list[_PlaneDataFrame] = []
        # (speed r1) same offsets and tests as before, cheapest byte test first: a minimal record has 0xF0 at
        # +79 and 0 at +48, a fixed one 1 at +48, so most offsets are passed over without slicing a record
        zero6 = b"\0" * 6
        for body in range(len(payload) - 80):
            flag = payload[body + 48]
            if flag == 0 and payload[body + 79] == 0xF0:
                tagged = body in declared or (
                    body >= 8
                    and payload[body - 8:body - 2] == zero6
                    and bool(_u16(payload, body - 2) & 0x8000)
                    and _u16(payload, body - 2) != 0xFFFF
                )
                if tagged:
                    frame = _minimal_plane_data(payload[body:body + 81])
                    if frame is not None:
                        self.minimal.append(_PlaneDataFrame(body, body + 81, frame))
            if flag == 1 and body not in declared:
                frame = _fixed_face_frame(payload[body:body + 97])
                if frame is not None:
                    self.fixed.append(_PlaneDataFrame(body, body + 97, frame))
        if not self.minimal and not self.fixed:
            return
        zero24 = b"\0" * 24
        for body in range(len(payload) - 81):
            # a u axis of all-zero bytes can never pass (|u| must be 0.5 to 2): not read further
            if payload[body + 64] == 0 and payload[body + 81] == 0 and payload[body + 40:body + 64] != zero24:
                for frame in _compact_plane_data(payload[body:body + 82]):
                    self.compact.append(_PlaneDataFrame(body, body + 82, frame))

    @staticmethod
    def _in_range(records, start: int, end: int):
        return [
            record for record in records
            if start <= record.offset and record.end <= end
        ]

    def unique(self, start: int, end: int) -> _Frame | None:
        compact = self._in_range(self.compact, start, end)
        minimal = self._in_range(self.minimal, start, end)
        fixed = self._in_range(self.fixed, start, end)
        if minimal or fixed:
            # Only the first compact record after the sketch's own plane
            # record (both of its readings) witnesses the support plane. One
            # ahead of it is a leftover of the part's default planes, written
            # into most sketches of food_processor's parts; later ones are the
            # sketch's references to other planes or faces.
            first = min(record.offset for record in minimal + fixed)
            compact = [record for record in compact if record.offset > first]
            if compact:
                witness = compact[0].offset
                compact = [record for record in compact if record.offset == witness]
        if minimal:
            frame = _unique(minimal, lambda record: record.frame)
            if frame is None:
                return None
            if all(_coplanar(frame, record.frame) for record in compact):
                return frame
            return None
        if not fixed or not compact:
            return None
        frame = _unique(fixed, lambda record: record.frame)
        if frame is None:
            return None
        if all(
            _coplanar(frame, record.frame) and _same_orientation(frame, record.frame)
            for record in compact
        ):
            return frame
        return None

    def offset_plane(
        self,
        start: int,
        end: int,
        scalars: list,
        names: list[NameRecord],
    ) -> _Frame | None:
        """Accept a datum offset only with a matching native D1 witness."""

        minimal = self._in_range(self.minimal, start, end)
        compact = self._in_range(self.compact, start, end)
        frame = _unique(minimal, lambda record: record.frame)
        if frame is None or not compact:
            return None
        if not all(_same_orientation(frame, record.frame) for record in compact):
            return None
        if _unique(compact, lambda record: record.frame.origin) is None:
            return None
        by_offset = {name.offset: name for name in names}
        distances = [
            abs(scalar.value) * 1000.0
            for scalar in scalars
            if start < scalar.name_offset < end
            and by_offset.get(scalar.name_offset) is not None
            and by_offset[scalar.name_offset].value == "D1"
        ]
        if not distances:
            return None
        displacement = abs(_dot(frame.origin, frame.normal))
        if displacement <= 0.0:
            return None
        if any(not math.isclose(distances[0], value, rel_tol=1.0e-9, abs_tol=1.0e-8) for value in distances[1:]):
            return None
        if math.isclose(displacement, distances[0], rel_tol=1.0e-9, abs_tol=1.0e-8):
            return frame
        return None

    def offset_pair(
        self,
        start: int,
        end: int,
        scalars: list,
        names: list[NameRecord],
    ) -> _Frame | None:
        """An offset plane stored as two face-plane records: its own, then its reference.

        collar Plane5 and Plane6 (SOLIDWORKS 2009) hold no minimal record. The first fixed
        record is the new plane and the second the plane it is offset from; the two are
        parallel and lie the plane's one D1 apart.
        """

        if self._in_range(self.minimal, start, end):
            return None
        fixed = self._in_range(self.fixed, start, end)
        if len(fixed) != 2:
            return None
        own, reference = fixed[0].frame, fixed[1].frame
        if abs(abs(_dot(own.normal, reference.normal)) - 1.0) > _EPS_FRAME:
            return None
        by_offset = {name.offset: name for name in names}
        distances = [
            abs(scalar.value) * 1000.0
            for scalar in scalars
            if start < scalar.name_offset < end
            and by_offset.get(scalar.name_offset) is not None
            and by_offset[scalar.name_offset].value == "D1"
        ]
        if len(distances) != 1 or distances[0] <= 0.0:
            return None
        separation = abs(_dot(_subtract(own.origin, reference.origin), own.normal))
        if math.isclose(separation, distances[0], rel_tol=1.0e-9, abs_tol=1.0e-8):
            return own
        return None

    def has_records(self, start: int, end: int) -> bool:
        if self._in_range(self.minimal, start, end):
            return True
        return bool(
            self._in_range(self.fixed, start, end)
            and self._in_range(self.compact, start, end)
        )


class _FacePlaneIndex:
    def __init__(self, payload: bytes, classes: list[tuple[int, str]]):
        self.records: list[_FaceFrame] = []
        self.sketch_frames: dict[int, _Frame] = {}
        for offset, class_name in classes:
            if class_name != "moFaceRefPlnData_c":
                continue
            body = offset + 6 + len(class_name)
            end = body + 97
            if end > len(payload):
                continue
            frame = _fixed_face_frame(payload[body:end])
            if frame is not None:
                self.records.append(_FaceFrame(offset, end, frame))
                self.sketch_frames[offset] = _face_sketch_frame(payload[body:end])

    def _in_range(self, start: int, end: int):
        return [
            record for record in self.records
            if start <= record.offset and record.end <= end
        ]

    def unique(self, start: int, end: int) -> _Frame | None:
        return _unique(self._in_range(start, end), lambda record: record.frame)

    def has_records(self, start: int, end: int) -> bool:
        return bool(self._in_range(start, end))

    def unique_sketch(self, start: int, end: int) -> _Frame | None:
        return _unique(
            self._in_range(start, end), lambda record: self.sketch_frames.get(record.offset)
        )


def _unique(records, value):
    iterator = iter(records)
    try:
        first = next(iterator)
    except StopIteration:
        return None
    selected = value(first)
    if any(value(record) != selected for record in iterator):
        return None
    return selected


class _PlaneIndex:
    def __init__(self, payload: bytes):
        self.payload_len = len(payload)
        class_at = payload.find(_CLASS_NAME)
        self.class_end = None if class_at < 0 else class_at + len(_CLASS_NAME)
        self.declared: list[_Declared] = []
        cursor = 0
        while True:
            marker = payload.find(b"\x3f", cursor)
            if marker < 0:
                break
            cursor = marker + 1
            start = marker - 46
            if start < 0 or start + _DECLARED_LEN > len(payload):
                continue
            decoded = _declared_record(payload[start:start + _DECLARED_LEN])
            if decoded is not None:
                source, front = decoded
                self.declared.append(_Declared(start, source, front))

        self.components: list[_Component] = []
        self.component_frames: list[_ComponentFrame] = []
        self.principal_components: list[_PrincipalComponent] = []
        cursor = 0
        while True:
            sentinel = payload.find(_SENTINEL, cursor)
            if sentinel < 0:
                break
            cursor = sentinel + 1
            count = sentinel - 1
            start = count - 122
            if count < 0 or start < 0 or start + _COMPONENT_LEN > len(payload):
                continue
            if payload[count] not in (2, 3, 4):
                continue
            record = payload[start:start + _COMPONENT_LEN]
            principal = _principal_component(record)
            if principal is not None:
                source, frame = principal
                self.principal_components.append(_PrincipalComponent(start, source, frame))
            source = _component_reference(record)
            if source is not None:
                self.components.append(_Component(start, source))
            frame = _component_frame(record)
            if frame is not None:
                self.component_frames.append(_ComponentFrame(start, _u32(record, 0), frame))

    @staticmethod
    def _in_range(records, start: int, end: int, width: int):
        if start > end or start < 0:
            return []
        return [record for record in records if start <= record.offset and record.offset + width <= end]

    def _declared_in(self, start: int, end: int):
        if self.class_end is None:
            return []
        return self._in_range(self.declared, max(start, self.class_end), end, _DECLARED_LEN)

    def _declared_source(self, start: int, end: int) -> int | None:
        return _unique(self._declared_in(start, end), lambda record: record.source)

    def reference_source(self, start: int, end: int) -> int | None:
        if start > end or end > self.payload_len:
            return None
        selected = self._declared_source(start, end)
        components = self._in_range(self.components, start, end, _COMPONENT_LEN)
        sources = ([] if selected is None else [selected]) + [record.source for record in components]
        return _unique(sources, lambda source: source)

    def profile_source_route(self, context: int, start: int, end: int) -> tuple[str, int] | None:
        source = self.reference_source(start, end)
        if source is not None:
            return "Profile", source
        source = self.reference_source(context, end)
        if source is not None:
            return "Context", source
        source = self._declared_source(0, self.payload_len)
        if source is None:
            source = self.reference_source(0, self.payload_len)
        return None if source is None else ("Lane", source)

    def profile_declared_source(self, context: int, start: int, end: int) -> int | None:
        source = self._declared_source(start, end)
        return source if source is not None else self._declared_source(context, end)

    def principal_profile_plane(self, start: int, end: int) -> _Frame | None:
        if self._in_range(self.component_frames, start, end, _COMPONENT_LEN):
            return None
        return _unique(
            self._in_range(self.principal_components, start, end, _COMPONENT_LEN),
            lambda record: record.frame,
        )

    def has_component_frame(self, start: int, end: int) -> bool:
        return bool(self._in_range(self.component_frames, start, end, _COMPONENT_LEN))

    def profile_component_frame(self, context: int, start: int, end: int) -> _Frame | None:
        if start > end or end > self.payload_len:
            return None
        frame = _unique(
            self._in_range(self.component_frames, start, end, _COMPONENT_LEN),
            lambda record: record.frame,
        )
        if frame is not None or context > end:
            return frame
        return _unique(
            self._in_range(self.component_frames, context, end, _COMPONENT_LEN),
            lambda record: record.frame,
        )

    def has_principal_record(self, start: int, end: int) -> bool:
        return bool(self._in_range(self.principal_components, start, end, _COMPONENT_LEN))

    def holds_plane_record(self, start: int, end: int) -> bool:
        return any((
            self._declared_in(start, end),
            self._in_range(self.components, start, end, _COMPONENT_LEN),
            self._in_range(self.component_frames, start, end, _COMPONENT_LEN),
            self._in_range(self.principal_components, start, end, _COMPONENT_LEN),
        ))


def _inverse_component(frame: _Frame) -> _Frame:
    """The component frame read the other way: its last three doubles as the translation that
    follows the rotation from model to sketch axes, so the sketch origin is -(t0 u + t1 v + t2 n)."""
    v_axis = _cross(frame.normal, frame.u_axis)
    t = frame.origin
    origin = tuple(-(t[0] * frame.u_axis[i] + t[1] * v_axis[i] + t[2] * frame.normal[i]) for i in range(3))
    return _Frame(origin, frame.normal, frame.u_axis, frame.principal)


def _rigid_inverse(frame: _Frame) -> _Frame:
    """The component frame's full rigid inverse: the stored basis M (columns u, v, n) and
    translation t map model to sketch axes, so the sketch frame has axes M^T and origin -M^T t.
    Tried only when ``_inverse_component`` (which keeps the axes) does not land on the plane:
    piston male Sketch2 (u = z, n = -x, t = (0, 0, -740)) becomes u = -z, n = x at x = 740 on Plane1."""
    v_axis = _cross(frame.normal, frame.u_axis)
    u_axis, normal, t = frame.u_axis, frame.normal, frame.origin
    return _Frame(
        (-_dot(u_axis, t), -_dot(v_axis, t), -_dot(normal, t)),
        (u_axis[2], v_axis[2], normal[2]),
        (u_axis[0], v_axis[0], normal[0]),
        frame.principal,
    )


def _coplanar(reference: _Frame, candidate: _Frame) -> bool:
    reference_length = _norm(reference.normal)
    candidate_length = _norm(candidate.normal)
    if not math.isfinite(reference_length) or not math.isfinite(candidate_length):
        return False
    if reference_length <= 0.0 or candidate_length <= 0.0:
        return False
    alignment = _dot(reference.normal, candidate.normal) / (reference_length * candidate_length)
    if abs(abs(alignment) - 1.0) > _EPS_COPLANAR:
        return False
    displacement = _subtract(candidate.origin, reference.origin)
    distance = _dot(displacement, reference.normal) / reference_length
    scale = max(1.0, *(abs(value) for value in reference.origin + candidate.origin))
    return abs(distance) <= _EPS_COPLANAR * scale


def _principal_profile_frame(
    index: _PlaneIndex,
    plane_frames: dict[int, _Frame],
    context: int,
    start: int,
    end: int,
) -> _Frame | None:
    frame = index.principal_profile_plane(start, end)
    if frame is None or index.has_component_frame(min(context, start), end):
        return None
    route = index.profile_source_route(context, start, end)
    declared_front = False
    if route is not None:
        source = route[1]
        reference = plane_frames.get(source)
        declared_front = (
            index.profile_declared_source(context, start, end) == source
            and reference == _FRONT
        )
    if index.reference_source(start, end) is None or declared_front:
        return frame
    return None


def _principal_parent(
    plane_frames: dict[int, _Frame],
    by_object: dict[int, NameRecord | None],
    principal: str,
) -> str | None:
    candidates = [
        by_object.get(source)
        for source, frame in plane_frames.items()
        if frame.principal == principal and by_object.get(source) is not None
    ]
    if not candidates:
        return None
    first = candidates[0]
    if any(candidate.offset != first.offset for candidate in candidates[1:]):
        return None
    return first.value


_SUPPORT_LEAD = b"\xff" * 8 + b"\0" * 20
_SUPPORT_TAG = b"\x68\x42\x00\x00"


def _support_reference(payload: bytes, start: int, end: int) -> int | None:
    """The object id in the last support record of a feature's range: 8 bytes ff, 20 zero bytes,
    (SOLIDWORKS 2024: 68 42 00 00), then the u32 id of the plane the feature was made on. Sketches on
    offset planes saved by SOLIDWORKS 2022-2024 hold no other plane record (40-plane-offset Sketch2 ->
    Plane1)."""

    found = None
    cursor = payload.find(_SUPPORT_LEAD, start)
    while 0 <= cursor and cursor + len(_SUPPORT_LEAD) + 8 <= end:
        at = cursor + len(_SUPPORT_LEAD)
        if payload[at:at + 4] == _SUPPORT_TAG:
            at += 4
        if at + 4 <= end:
            found = _u32(payload, at) or found
        cursor = payload.find(_SUPPORT_LEAD, cursor + 1)
    return found


def _feature_names(payload: bytes, names: list[NameRecord]):
    valid = [
        name for name in names
        if 0 <= name.offset <= len(payload) and name.object_id not in (None, 0, _SENTINEL32)
    ]
    valid.sort(key=lambda name: name.offset)
    by_offset: dict[int, list[NameRecord]] = {}
    by_object: dict[int, NameRecord | None] = {}
    for name in valid:
        by_offset.setdefault(name.offset, []).append(name)
        if name.object_id in by_object:
            by_object[name.object_id] = None
        else:
            by_object[name.object_id] = name
    return by_offset, by_object


def read_sketch_frames(
    payload: bytes,
    names: list[NameRecord],
    errors: list[dict],
    version: int | None = None,
) -> dict[int, dict]:
    """Return feature-offset keyed sketch-to-model support-plane transforms.

    Compact class tokens without a proven sketch declaration are admitted only
    when their own feature object holds plane evidence.  A declared
    ``moProfileFeature_c`` may also use the preceding-object and lane-default
    binding routes.  Unsupported custom references and cadmpeg's assumed Front
    fallback are intentionally left unresolved.
    """

    index = _PlaneIndex(payload)
    scalars = read_scalars(payload, names)
    by_offset, by_object = _feature_names(payload, names)
    class_records = read_classes(payload)
    declarations = {
        offset + 6 + len(class_name.encode("ascii")): class_name
        for offset, class_name in class_records
    }
    face_index = _FacePlaneIndex(payload, class_records)
    inverse_index = _InversePlaneIndex(payload)
    plane_data_index = _PlaneDataIndex(payload, class_records)

    frame_candidates: dict[int, list[_Frame]] = {}
    for record in index.declared:
        if (
            record.front
            and index.class_end is not None
            and record.offset >= index.class_end
        ):
            frame_candidates.setdefault(record.source, []).append(_FRONT)
    for record in index.principal_components:
        sources = [record.source]
        if (
            record.offset >= 4
            and payload[record.offset + 4:record.offset + 8] == b"\0" * 4
        ):
            padded_source = _u32(payload, record.offset - 4)
            if (
                padded_source not in (0, _SENTINEL32, record.source)
                and by_object.get(padded_source) is not None
            ):
                sources.append(padded_source)
        for source in sources:
            frame_candidates.setdefault(source, []).append(record.frame)
    plane_frames: dict[int, _Frame] = {}
    for source, candidates in frame_candidates.items():
        frame = _unique(candidates, lambda candidate: candidate)
        if frame is not None:
            plane_frames[source] = frame

    offsets = sorted(by_offset)
    frames: dict[int, dict] = {}
    decoded: dict[int, _Frame] = {}
    for position, start in enumerate(offsets):
        owners = by_offset[start]
        if len(owners) != 1:
            continue
        declared_class = declarations.get(start)
        identified_sketch = declared_class == "moProfileFeature_c"
        if declared_class is not None and not identified_sketch:
            continue
        context = offsets[position - 1] if position else 0
        end = offsets[position + 1] if position + 1 < len(offsets) else len(payload)
        if end in by_offset and len(by_offset[end]) == 1:
            tail = _profile_tail_transform(
                payload, owners[0], by_offset[end][0], declarations, face_index, plane_data_index
            )
            if tail is not None:
                frame, principal = tail
                result = {"to_model": _to_model(frame)}
                if principal is not None:
                    parent = next(
                        (name.value for name in names if name.value == principal and name.object_id is not None),
                        None,
                    )
                    if parent is not None:
                        result["parents"] = [parent]
                frames[start] = result
                continue
        face_records = face_index.has_records(start, end)
        inverse_records = inverse_index.has_records(start, end)
        plane_data_records = plane_data_index.has_records(start, end)
        own_records = (
            index.holds_plane_record(start, end)
            or face_records
            or inverse_records
            or plane_data_records
        )
        if not identified_sketch and not own_records:
            # An offset plane read only for the sketches placed on it (see the inverse
            # reading below); it gives no frame of its own to the tree.
            pair = plane_data_index.offset_pair(start, end, scalars, names)
            if pair is not None:
                decoded[start] = pair
                continue
            # A sketch with no plane record of its own whose support record names a plane this
            # pass already read (SOLIDWORKS 2024 sketches on offset planes): that plane's frame.
            # Only sketches read it (normalize: "support_record" frames never place a plane).
            plane_name = by_object.get(_support_reference(payload, start, end))
            plane = decoded.get(plane_name.offset) if plane_name is not None else None
            if plane is not None:
                frames[start] = {
                    "to_model": _to_model(plane), "parents": [plane_name.value], "support_record": True,
                }
            continue

        frame = _principal_profile_frame(index, plane_frames, context, start, end)
        parent = None
        offset_witness = None
        if frame is not None:
            parent = _principal_parent(plane_frames, by_object, frame.principal)
        else:
            route = index.profile_source_route(context, start, end)
            source = route[1] if route is not None else None
            reference = plane_frames.get(source) if source is not None else None
            face = face_index.unique(start, end)
            inverse = inverse_index.unique(start, end)
            plane_data = plane_data_index.unique(start, end)
            if plane_data is None and not identified_sketch:
                plane_data = plane_data_index.offset_plane(start, end, scalars, names)
                offset_witness = plane_data
            direct_binding = False
            assumed_front_fallback = (
                source == 2
                and reference == _FRONT
                and index.has_principal_record(start, end)
            )
            if not assumed_front_fallback:
                component = index.profile_component_frame(context, start, end)
                lane_default = route is not None and route[0] == "Lane"
                direct_conflict = (
                    inverse_records and inverse is None
                    or face_records and face is None
                    or plane_data_records and plane_data is None
                    or inverse is not None and face is not None and not _coplanar(face, inverse)
                    or plane_data is not None and inverse is not None and not _coplanar(plane_data, inverse)
                    or plane_data is not None and face is not None and not _coplanar(plane_data, face)
                )
                if inverse is not None and lane_default and not direct_conflict:
                    frame = inverse
                    direct_binding = True
                elif plane_data is not None and lane_default and not direct_conflict:
                    frame = plane_data
                    direct_binding = True
                elif face is not None and lane_default and not direct_conflict:
                    frame = face
                    direct_binding = True
                elif direct_conflict and lane_default and component is None:
                    pass
                elif (
                    route is not None
                    and route[0] == "Context"
                    and not direct_conflict
                    and component is not None
                    and not index.has_component_frame(start, end)
                    and (inverse or plane_data or face) is not None
                    and not _coplanar(component, inverse or plane_data or face)
                    and _own_plane_record_wins()
                ):
                    # sketchown r1: no plane reference and no plane component in this sketch's own records, so
                    # both came from the sketch before it (ValveTransparentPart2 Sketch23 after Sketch5 on Plane1),
                    # but its own records hold one plane that disagrees (the bottom face, y = -10, where the
                    # stored body has Cut-Extrude13's bore along y). The sketch's own record is its support.
                    frame = inverse or plane_data or face
                    direct_binding = True
                elif (
                    reference is not None
                    and component is None
                    and face is not None
                    and not direct_conflict
                    and not inverse_records
                    and not plane_data_records
                    and not _coplanar(reference, face)
                    and face_index.unique_sketch(start, end) is not None
                ):
                    # A sketch whose only own record is one fixed face plane away from the
                    # lane's reference plane (piston female Sketch2 on the plane at the end
                    # of 3DSketch1, x = 700): the face plane is its support.
                    frame = face_index.unique_sketch(start, end)
                    direct_binding = True
                elif reference is not None:
                    if component is not None and _coplanar(reference, component):
                        frame = component
                    else:
                        frame = reference
                elif component is not None:
                    frame = component
                    # A sketch on an offset plane whose own frame this pass already read
                    # (collar Sketch2 on Plane4): when the component lies off that plane and its
                    # inverse reading lies on it, the inverse reading is the sketch's frame.
                    plane_name = by_object.get(source) if source is not None else None
                    plane = decoded.get(plane_name.offset) if plane_name is not None else None
                    if plane is not None and not _coplanar(plane, component):
                        # The full rigid inverse only for files before SOLIDWORKS 2025, whose
                        # components carry no local origin (planes_2025 handles those).
                        readings = [_inverse_component(component)]
                        if version is not None and version < 18000:
                            readings.append(_rigid_inverse(component))
                        for reading in readings:
                            if _coplanar(plane, reading):
                                frame = reading
                                break
                elif inverse is not None:
                    frame = inverse
                    direct_binding = True
                elif plane_data is not None:
                    frame = plane_data
                    direct_binding = True
                elif face is not None:
                    frame = face
                    direct_binding = True
            if frame is not None and source is not None and not direct_binding:
                plane_name = by_object.get(source)
                parent = plane_name.value if plane_name is not None else None

        if frame is not None:
            result = {"to_model": _to_model(frame)}
            if parent is not None:
                result["parents"] = [parent]
            if offset_witness is not None and frame is offset_witness:
                # A datum plane's own frame, proven by its D1 (40-plane-offset Plane1 at 28 mm):
                # normalize places the plane there.
                result["offset_plane"] = True
            frames[start] = result
            decoded[start] = frame
        elif own_records:
            errors.append(diagnostic(
                f"sketch feature {start}",
                "native plane records do not identify one support frame",
            ))
    return frames
