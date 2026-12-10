"""Build eight selectable tab cells from the existing Exercise 18 master sketch."""

from math import isclose

import Part

from .lateral_profile import BASE_ARRANGEMENT, EPSILON, NEW_ROLES, lobe_envelope, touches, v


FACE_NAMES = [f"Face{index}" for index in range(1, 9)]


def expected_boundaries(side):
    opposite = "flank-A" if side == "upper" else "flank-B"
    adjacent = "flank-B" if side == "upper" else "flank-A"
    left = f"left-{adjacent}"
    right = f"right-{opposite}"
    left_tab = f"{side}-{opposite}"
    right_tab = f"{side}-{adjacent}"
    rail = f"{side}-rail"
    return (
        {"center-circle", left, left_tab},
        {"center-circle", left, right, left_tab, right_tab, rail},
        {"center-circle", right, right_tab},
        {left_tab, right_tab, rail, f"{side}-R5", f"{side}-tip"},
    )


def selected_tab_regions(sketch, indices):
    geometry = sketch.Geometry
    if len(geometry) != 28 or list(indices) != list(range(14, 28)):
        raise ValueError("Expected the measured 28-curve master sketch")
    if any(not sketch.getConstruction(index) for index in indices):
        raise ValueError("Tab curves must remain construction geometry in the earlier Pad profiles")

    names = dict(zip(NEW_ROLES, indices, strict=True))
    original_roles = {0: "lower-rail", 2: "upper-rail", 13: "center-circle"}
    original_roles.update({index: name for name, index in names.items()})
    arrangement = BASE_ARRANGEMENT + tuple(indices)
    frame = Part.Face(Part.makePolygon([v(-100, -65), v(100, -65), v(100, 65),
                                        v(-100, 65), v(-100, -65)]))
    pattern, images = frame.generalFuse([geometry[index].toShape() for index in arrangement])
    descendants = {original_roles.get(index, str(index)): tuple(edge for item in copies for edge in item.Edges)
                   for index, copies in zip(arrangement, images[1:], strict=True)}
    cells = []
    for side in ("upper", "lower"):
        envelope = lobe_envelope(geometry, names, side)
        hole = Part.Face(Part.Wire(geometry[names[f"{side}-R5"]].toShape()))
        target = envelope.cut(hole)
        matched = {}
        for face in pattern.Faces:
            if face.Area <= EPSILON or not isclose(face.common(target).Area, face.Area,
                                                   rel_tol=0, abs_tol=EPSILON):
                continue
            parents = frozenset(role for role, edges in descendants.items() if touches(face, edges))
            if parents in matched:
                raise ValueError(f"Two {side} tab regions share the same source boundaries")
            matched[parents] = face
        required = tuple(map(frozenset, expected_boundaries(side)))
        if set(matched) != set(required) or not isclose(sum(face.Area for face in matched.values()),
                                                        target.Area, rel_tol=0, abs_tol=EPSILON):
            raise ValueError(f"Expected four exact trimmed regions from the {side} tab boundary")
        cells.extend(matched[parents] for parents in required)
    return cells


class EightTabRegionProfile:
    """Regenerate both sets of four tab faces from the shared sketch."""

    def __init__(self, obj, sketch, indices):
        obj.addProperty("App::PropertyLink", "MasterSketch", "Profile", "Shared Exercise 18 sketch")
        obj.addProperty("App::PropertyIntegerList", "ConstructionIndices", "Profile", "Four lobes and two circles")
        obj.MasterSketch = sketch
        obj.ConstructionIndices = list(indices)
        obj.setEditorMode("MasterSketch", 1)
        obj.setEditorMode("ConstructionIndices", 2)
        obj.Proxy = self

    def execute(self, obj):
        try:
            faces = selected_tab_regions(obj.MasterSketch, obj.ConstructionIndices)
        except ValueError:
            obj.Shape = Part.Shape()
            raise
        obj.Shape = Part.makeCompound(faces)

    def dumps(self):
        return None

    def loads(self, _state):
        pass
