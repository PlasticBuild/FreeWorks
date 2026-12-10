# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native 2024 loose-sketch support, coordinate frames, and display bounds."""
from math import dist, isfinite, sqrt
from struct import pack, unpack_from

from .native_body_position import require


# The columns of the stored matrix are the native sketch U, V and normal axes
# in model coordinates. Preserve the native signed zeros when serializing.
FRAMES = {
    "XY_Plane": (2, 3, (1., 0., 0., 0., 1., 0., 0., 0., 1.)),
    "XZ_Plane": (3, 2, (1., 0., 0., 0., 0., 1., 0., -1., 0.)),
    "YZ_Plane": (4, 1, (-0., 0., 1., -0., 1., 0., -1., 0., 0.)),
}

_FREECAD_AXES = {
    "XY_Plane": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "XZ_Plane": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
    "YZ_Plane": ((0, 1, 0), (0, 0, 1), (1, 0, 0)),
}


def attached_plane(sketch):
    from FreeCAD import Vector

    body = sketch.getParentGeoFeatureGroup()
    require(
        body is not None and body.TypeId == "PartDesign::Body" and body.Placement.isIdentity()
        and sketch.TypeId == "Sketcher::SketchObject" and not sketch.MapReversed
        and sketch.AttachmentOffset.isIdentity() and sketch.MapMode in ("FlatFace", "ObjectXY")
        and len(sketch.AttachmentSupport) == 1,
        "A fresh origin sketch needs a single unshifted body plane",
    )
    plane, subelements = sketch.AttachmentSupport[0]
    require(
        plane in body.Origin.OriginFeatures and plane.TypeId == "App::Plane"
        and plane.Role in FRAMES and not any(subelements)
        and not sketch.ExternalGeometry and not sketch.ExpressionEngine,
        "Another plane or attachment is present",
    )
    directions = zip(_FREECAD_AXES["XY_Plane"], _FREECAD_AXES[plane.Role], strict=True)
    require(
        sketch.Placement.Base.Length < 1e-11 and all(
            (sketch.Placement.Rotation.multVec(Vector(*direction)) - Vector(*actual)).Length < 1e-12
            for direction, actual in directions
        ),
        "The actual mapped sketch has a different origin or basis",
    )
    return plane.Role


def fresh_role(sketch):
    """A detached sketch uses XY. Mapped sketches must reference their body's own origin."""
    if not sketch.AttachmentSupport:
        return "XY_Plane"
    return attached_plane(sketch)


def world(role, pair):
    matrix = FRAMES[role][2]
    u, v = pair
    return tuple(matrix[i] * u + matrix[i + 1] * v for i in (0, 3, 6))


def support_offset(history, source):
    owner, principal, matrix = FRAMES[source]
    # Both sketch families end with this typed attachment, origin and scale,
    # and 35-byte model stamp. Mask 1 inserts nine explicit transform doubles.
    mask = int(source != "XY_Plane")
    pos = len(history) - 82 - 72 * mask
    require(
        pos >= 5 and history[pos - 5:pos] == bytes.fromhex("0068420000")
        and unpack_from("<I", history, pos)[0] == owner
        and unpack_from("<I", history, pos + 4)[0] > 0
        and unpack_from("<HIb", history, pos + 8) == (0, principal, mask),
        "Unexpected source origin-plane owner",
    )
    if mask:
        require(history[pos + 15:pos + 87] == pack("<9d", *matrix), "Changed principal sketch frame")
    rest = pos + 15 + 72 * mask
    require(
        history[rest:rest + 32] == pack("<4d", 0., 0., 0., 1.)
        and history[rest + 32:rest + 35] == bytes(3)
        and history[rest + 35:rest + 43] == pack("<II", 4, 0xffffffff),
        "Unexpected origin/scale or terminal sketch descriptor",
    )
    return pos


def set_support(history, source, target):
    pos = support_offset(history, source)
    owner, principal, matrix = FRAMES[target]
    mask = int(target != "XY_Plane")
    old_end = pos + 15 + (72 if source != "XY_Plane" else 0)
    updated = (
        history[:pos] + pack("<I", owner) + history[pos + 4:pos + 10]
        + pack("<Ib", principal, mask) + (pack("<9d", *matrix) if mask else b"")
        + history[old_end:]
    )
    support_offset(updated, target)
    return updated


def world_bounds(points):
    """Return the physical model envelope and each principal view's padded display bounds."""
    require(
        len(points) >= 2 and all(len(p) == 3 and all(isfinite(x) for x in p) for p in points),
        "Invalid model points",
    )
    low = tuple(map(min, zip(*points)))
    high = tuple(map(max, zip(*points)))
    middle = tuple((a + b) / 2 for a, b in zip(low, high))
    half_extent = tuple((b - a) * .55 for a, b in zip(low, high))
    tight = (*middle, *high, *low, dist(middle, low))
    views = []
    for u, v, corner_u, corner_v in ((0, 1, -1, 1), (0, 2, -1, -1), (2, 1, 1, 1)):
        width = half_extent[u] or half_extent[v]
        height = half_extent[v] or half_extent[u]
        require(width > 0 and height > 0, "Degenerate displayed sketch projection")
        center = [0.] * 3
        center[u], center[v] = middle[u], middle[v]
        top, bottom, corner = center[:], center[:], center[:]
        top[u] += width
        top[v] += height
        bottom[u] -= width
        bottom[v] -= height
        corner[u] += corner_u * width
        corner[v] += corner_v * height
        diagonal = sqrt(width * width + height * height)
        views.append(((*center, *top, *bottom, diagonal), (width, -width, height, -height), tuple(corner)))
    return tight, views


def source_plane(payload):
    """Read the terminal native support and verify its stored transform."""
    for role in FRAMES:
        try:
            support_offset(payload, role)
        except ValueError:
            continue
        return role
    raise ValueError("Unsupported terminal sketch support or transform")


def require_source_placement(sketch, role):
    from FreeCAD import Vector

    matrix = FRAMES[role][2]
    axes = enumerate(_FREECAD_AXES["XY_Plane"])
    require(
        sketch.Placement.Base.Length < 1e-10 and all(
            (sketch.Placement.Rotation.multVec(Vector(*axis)) - Vector(*matrix[column::3])).Length < 1e-10
            for column, axis in axes
        ),
        "The original loose sketch placement changed",
    )

