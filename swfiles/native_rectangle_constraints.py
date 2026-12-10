# SPDX-License-Identifier: LGPL-2.1-or-later
"""Extract the driving endpoint constraints of an origin-anchored rectangular sketch."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any, Literal

DimRole = Literal["width", "height"]

_LEN_TOL = 1e-6
_SUPPORTED_CONSTRAINT_TYPES = frozenset(
    {"Coincident", "Horizontal", "Vertical", "DistanceX", "DistanceY"}
)
_ROOT_GEOM_INDEX = -1
_ROOT_POINT_POS = 1
_UNSET_GEOM_INDEX = -2000


@dataclass(frozen=True)
class DrivingDimensionRecord:
    role: DimRole
    constraint_index: int
    constraint_type: Literal["DistanceX", "DistanceY"]
    name: str
    value_mm: float
    signed_value_mm: float
    sign: int
    first: int
    first_pos: int
    second: int
    second_pos: int


@dataclass(frozen=True)
class CoincidentRecord:
    constraint_index: int
    first: int
    first_pos: int
    second: int
    second_pos: int
    is_origin_anchor: bool


@dataclass(frozen=True)
class RectangleConstraintMap:
    sketch_name: str
    sketch_label: str
    x_min: float
    x_max: float
    y_min: float
    y_max: float
    width: DrivingDimensionRecord
    height: DrivingDimensionRecord
    horizontal_edges: tuple[int, ...]
    vertical_edges: tuple[int, ...]
    coincident_links: tuple[CoincidentRecord, ...]
    origin_anchors: tuple[tuple[int, int], ...]


def _near(a: float, b: float, tol: float = _LEN_TOL) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=tol)


def _vec3(v: Any) -> tuple[float, float, float]:
    return (float(v.x), float(v.y), float(v.z))


def _is_construction(sketch: Any, index: int, geom: Any) -> bool:
    if hasattr(sketch, "getConstruction"):
        return bool(sketch.getConstruction(index))
    return bool(getattr(geom, "Construction", False))


def _check_xy_placement(sketch: Any) -> None:
    import FreeCAD as App

    placement = getattr(sketch, "Placement", None)
    if placement is None:
        raise ValueError("sketch is missing Placement")

    o = _vec3(placement.multVec(App.Vector(0.0, 0.0, 0.0)))
    vx = _vec3(placement.multVec(App.Vector(1.0, 0.0, 0.0)))
    vy = _vec3(placement.multVec(App.Vector(0.0, 1.0, 0.0)))
    vz = _vec3(placement.multVec(App.Vector(0.0, 0.0, 1.0)))

    ex = (vx[0] - o[0], vx[1] - o[1], vx[2] - o[2])
    ey = (vy[0] - o[0], vy[1] - o[1], vy[2] - o[2])
    ez = (vz[0] - o[0], vz[1] - o[1], vz[2] - o[2])

    if not _near(o[2], 0.0):
        raise ValueError(f"sketch origin Z must be 0.0, got {o[2]}")
    if not (_near(ex[2], 0.0) and _near(ey[2], 0.0)):
        raise ValueError("sketch must lie in model XY plane")
    if not (_near(ez[0], 0.0) and _near(ez[1], 0.0) and _near(ez[2], 1.0)):
        raise ValueError(f"sketch normal must be +Z, got {ez}")

    nx = math.sqrt(ex[0] * ex[0] + ex[1] * ex[1] + ex[2] * ex[2])
    ny = math.sqrt(ey[0] * ey[0] + ey[1] * ey[1] + ey[2] * ey[2])
    dot = ex[0] * ey[0] + ex[1] * ey[1] + ex[2] * ey[2]
    if not (_near(nx, 1.0) and _near(ny, 1.0) and _near(dot, 0.0)):
        raise ValueError("sketch placement must be rigid (no scaling or shear)")


def _expression_targets_constraint(
    expr_engine: Any,
    constraint_index: int,
    constraint_name: str,
) -> str | None:
    if not expr_engine:
        return None
    idx_pat = re.compile(rf"(?:^|\.)Constraints\[{constraint_index}\]$")
    name_pats: list[re.Pattern[str]] = []
    if constraint_name:
        escaped = re.escape(constraint_name)
        name_pats.append(re.compile(rf"(?:^|\.)Constraints\.{escaped}$"))
        name_pats.append(re.compile(rf"(?:^|\.)Constraints\[['\"]{escaped}['\"]\]$"))

    for entry in expr_engine:
        if not isinstance(entry, (tuple, list)) or len(entry) < 2:
            continue
        prop_path, expr = str(entry[0]), str(entry[1])
        if idx_pat.search(prop_path):
            return expr
        for pat in name_pats:
            if pat.search(prop_path):
                return expr
    return None


def _local_point(
    local_segments: list[tuple[tuple[float, float], tuple[float, float]]],
    geom_idx: int,
    pos: int,
    label: str,
) -> tuple[float, float]:
    if geom_idx == _ROOT_GEOM_INDEX and pos == _ROOT_POINT_POS:
        return (0.0, 0.0)
    if not (0 <= geom_idx < len(local_segments)):
        raise ValueError(f"{label}: geometry index {geom_idx} out of range")
    if pos == 1:
        return local_segments[geom_idx][0]
    if pos == 2:
        return local_segments[geom_idx][1]
    raise ValueError(f"{label}: unsupported vertex position {pos} (expected 1=Start or 2=End)")


def inspect_rectangle_constraints(sketch: Any) -> RectangleConstraintMap:
    """Inspect a corner-anchored XY rectangle SketchObject and map its driving dimensions and constraints."""
    import Part

    if sketch is None or getattr(sketch, "TypeId", "") != "Sketcher::SketchObject":
        raise ValueError(
            f"expected Sketcher::SketchObject, got {getattr(sketch, 'TypeId', type(sketch).__name__)!r}"
        )

    ext_geom = getattr(sketch, "ExternalGeometry", ()) or ()
    if len(ext_geom) > 0:
        raise ValueError("external geometry links are not supported")

    _check_xy_placement(sketch)

    geoms = list(getattr(sketch, "Geometry", ()) or ())
    local_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    world_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    geom_is_horiz: dict[int, bool] = {}

    for idx, geom in enumerate(geoms):
        if _is_construction(sketch, idx, geom):
            raise ValueError(f"construction geometry at index {idx} is not supported")
        if not isinstance(geom, Part.LineSegment):
            raise ValueError(
                f"non-line geometry at index {idx} ({type(geom).__name__}) is not supported"
            )
        ls = _vec3(geom.StartPoint)
        le = _vec3(geom.EndPoint)
        ws = _vec3(sketch.Placement.multVec(geom.StartPoint))
        we = _vec3(sketch.Placement.multVec(geom.EndPoint))

        if not (_near(ls[2], 0.0) and _near(le[2], 0.0) and _near(ws[2], 0.0) and _near(we[2], 0.0)):
            raise ValueError(f"line segment {idx} does not lie in Z=0 plane")

        dx = le[0] - ls[0]
        dy = le[1] - ls[1]
        is_h = _near(dy, 0.0) and not _near(dx, 0.0)
        is_v = _near(dx, 0.0) and not _near(dy, 0.0)
        if not (is_h or is_v):
            raise ValueError(f"line segment {idx} is not axis-aligned in sketch XY")

        local_segments.append(((ls[0], ls[1]), (le[0], le[1])))
        world_segments.append(((ws[0], ws[1]), (we[0], we[1])))
        geom_is_horiz[idx] = is_h

    if len(local_segments) != 4:
        raise ValueError(f"expected exactly 4 Part.LineSegment edges, found {len(local_segments)}")

    # Verify closed 4-corner rectangle topology
    vertices: list[tuple[float, float]] = []

    def _vid(pt: tuple[float, float]) -> int:
        for i, existing in enumerate(vertices):
            if _near(pt[0], existing[0]) and _near(pt[1], existing[1]):
                return i
        vertices.append(pt)
        return len(vertices) - 1

    adj: dict[int, list[int]] = {}
    seen_edges: set[tuple[int, int]] = set()
    for idx, (p0, p1) in enumerate(local_segments):
        u, v = _vid(p0), _vid(p1)
        if u == v:
            raise ValueError(f"degenerate zero-length edge at index {idx}")
        key = (u, v) if u < v else (v, u)
        if key in seen_edges:
            raise ValueError(f"duplicate or overlapping edge at index {idx}")
        seen_edges.add(key)
        adj.setdefault(u, []).append(v)
        adj.setdefault(v, []).append(u)

    if len(vertices) != 4 or any(len(adj.get(i, ())) != 2 for i in range(4)):
        raise ValueError("edges do not form a single closed 4-corner rectangle")

    xs = [p[0] for p in vertices]
    ys = [p[1] for p in vertices]
    lx_min, lx_max = min(xs), max(xs)
    ly_min, ly_max = min(ys), max(ys)
    rect_w = lx_max - lx_min
    rect_h = ly_max - ly_min
    if rect_w <= _LEN_TOL or rect_h <= _LEN_TOL:
        raise ValueError("degenerate rectangle width or height")

    # World XY bounds
    wxs = [p[0] for seg in world_segments for p in seg]
    wys = [p[1] for seg in world_segments for p in seg]
    wx_min, wx_max = min(wxs), max(wxs)
    wy_min, wy_max = min(wys), max(wys)

    # Parse constraints
    constraints = list(getattr(sketch, "Constraints", ()) or ())
    expr_engine = getattr(sketch, "ExpressionEngine", ()) or ()

    horiz_edges: list[int] = []
    vert_edges: list[int] = []
    coincident_links: list[CoincidentRecord] = []
    origin_anchors: list[tuple[int, int]] = []
    closed_corners: set[int] = set()

    width_records: list[DrivingDimensionRecord] = []
    height_records: list[DrivingDimensionRecord] = []

    for c_idx, c in enumerate(constraints):
        ctype = str(getattr(c, "Type", ""))
        if ctype not in _SUPPORTED_CONSTRAINT_TYPES:
            raise ValueError(f"unsupported constraint type {ctype!r} at index {c_idx}")

        cname = str(getattr(c, "Name", "") or "")
        first = int(getattr(c, "First", _UNSET_GEOM_INDEX))
        first_pos = int(getattr(c, "FirstPos", 0))
        second = int(getattr(c, "Second", _UNSET_GEOM_INDEX))
        second_pos = int(getattr(c, "SecondPos", 0))

        if ctype == "Horizontal":
            if not (0 <= first < 4) or second != _UNSET_GEOM_INDEX:
                raise ValueError(f"Horizontal constraint at index {c_idx} must target a single edge")
            if not geom_is_horiz[first]:
                raise ValueError(f"Horizontal constraint at index {c_idx} targets non-horizontal edge {first}")
            if first in horiz_edges:
                raise ValueError(f"duplicate Horizontal constraint on edge {first}")
            horiz_edges.append(first)

        elif ctype == "Vertical":
            if not (0 <= first < 4) or second != _UNSET_GEOM_INDEX:
                raise ValueError(f"Vertical constraint at index {c_idx} must target a single edge")
            if geom_is_horiz[first]:
                raise ValueError(f"Vertical constraint at index {c_idx} targets non-vertical edge {first}")
            if first in vert_edges:
                raise ValueError(f"duplicate Vertical constraint on edge {first}")
            vert_edges.append(first)

        elif ctype == "Coincident":
            is_first_root = first == _ROOT_GEOM_INDEX and first_pos == _ROOT_POINT_POS
            is_second_root = second == _ROOT_GEOM_INDEX and second_pos == _ROOT_POINT_POS
            if is_first_root and is_second_root:
                raise ValueError(f"degenerate origin-to-origin Coincident at index {c_idx}")

            p1 = _local_point(local_segments, first, first_pos, f"Coincident[{c_idx}].First")
            p2 = _local_point(local_segments, second, second_pos, f"Coincident[{c_idx}].Second")
            if not (_near(p1[0], p2[0]) and _near(p1[1], p2[1])):
                raise ValueError(f"Coincident constraint at index {c_idx} links non-coincident points")

            if is_first_root or is_second_root:
                edge_ref = (second, second_pos) if is_first_root else (first, first_pos)
                origin_anchors.append(edge_ref)
                coincident_links.append(
                    CoincidentRecord(c_idx, first, first_pos, second, second_pos, True)
                )
            else:
                if first == second:
                    raise ValueError(f"self-coincident edge {first} at index {c_idx}")
                closed_corners.add(_vid(p1))
                coincident_links.append(
                    CoincidentRecord(c_idx, first, first_pos, second, second_pos, False)
                )

        elif ctype in ("DistanceX", "DistanceY"):
            driving = bool(getattr(c, "Driving", True))
            if not driving:
                raise ValueError(
                    f"reference/driven-only {ctype} constraint at index {c_idx} ({cname!r}) is not supported"
                )
            expr = _expression_targets_constraint(expr_engine, c_idx, cname)
            if expr is not None:
                raise ValueError(
                    f"expression on {ctype} constraint at index {c_idx} ({cname!r}): {expr!r} is not supported"
                )

            signed_val = float(getattr(c, "Value", math.nan))
            if not math.isfinite(signed_val) or _near(signed_val, 0.0):
                raise ValueError(f"{ctype} constraint at index {c_idx} has invalid value {signed_val!r}")

            if second == _UNSET_GEOM_INDEX:
                # Single-edge DistanceX/DistanceY
                if not (0 <= first < 4):
                    raise ValueError(f"{ctype} at index {c_idx} references invalid edge {first}")
                p1, p2 = local_segments[first]
            else:
                p1 = _local_point(local_segments, first, first_pos, f"{ctype}[{c_idx}].First")
                p2 = _local_point(local_segments, second, second_pos, f"{ctype}[{c_idx}].Second")

            if ctype == "DistanceX":
                span = abs(p2[0] - p1[0])
                if not (_near(span, rect_w) and _near(abs(signed_val), rect_w)):
                    raise ValueError(
                        f"DistanceX at index {c_idx} (value={signed_val}, span={span}) "
                        f"does not match rectangle width {rect_w}"
                    )
                width_records.append(
                    DrivingDimensionRecord(
                        role="width",
                        constraint_index=c_idx,
                        constraint_type="DistanceX",
                        name=cname,
                        value_mm=abs(signed_val),
                        signed_value_mm=signed_val,
                        sign=1 if signed_val > 0.0 else -1,
                        first=first,
                        first_pos=first_pos,
                        second=second,
                        second_pos=second_pos,
                    )
                )
            else:
                span = abs(p2[1] - p1[1])
                if not (_near(span, rect_h) and _near(abs(signed_val), rect_h)):
                    raise ValueError(
                        f"DistanceY at index {c_idx} (value={signed_val}, span={span}) "
                        f"does not match rectangle height {rect_h}"
                    )
                height_records.append(
                    DrivingDimensionRecord(
                        role="height",
                        constraint_index=c_idx,
                        constraint_type="DistanceY",
                        name=cname,
                        value_mm=abs(signed_val),
                        signed_value_mm=signed_val,
                        sign=1 if signed_val > 0.0 else -1,
                        first=first,
                        first_pos=first_pos,
                        second=second,
                        second_pos=second_pos,
                    )
                )

    if len(horiz_edges) != 2:
        raise ValueError(f"expected 2 Horizontal constraints, found {len(horiz_edges)}")
    if len(vert_edges) != 2:
        raise ValueError(f"expected 2 Vertical constraints, found {len(vert_edges)}")
    if len(closed_corners) != 4:
        raise ValueError(f"expected Coincident closure on all 4 corners, found {len(closed_corners)}")
    if len(origin_anchors) == 0:
        raise ValueError("rectangle must have an origin vertex anchor (Coincident to root point)")

    # Verify all origin anchors refer to the same single corner at (0, 0)
    anchored_vids = {_vid(_local_point(local_segments, g, p, "origin_anchor")) for g, p in origin_anchors}
    if len(anchored_vids) != 1:
        raise ValueError("multiple distinct corners anchored to origin")

    if len(width_records) != 1:
        raise ValueError(f"expected exactly 1 driving DistanceX (width) constraint, found {len(width_records)}")
    if len(height_records) != 1:
        raise ValueError(f"expected exactly 1 driving DistanceY (height) constraint, found {len(height_records)}")

    return RectangleConstraintMap(
        sketch_name=str(sketch.Name),
        sketch_label=str(sketch.Label),
        x_min=wx_min,
        x_max=wx_max,
        y_min=wy_min,
        y_max=wy_max,
        width=width_records[0],
        height=height_records[0],
        horizontal_edges=tuple(sorted(horiz_edges)),
        vertical_edges=tuple(sorted(vert_edges)),
        coincident_links=tuple(coincident_links),
        origin_anchors=tuple(origin_anchors),
    )

