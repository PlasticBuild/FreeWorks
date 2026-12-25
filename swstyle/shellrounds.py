# SPDX-License-Identifier: LGPL-2.1-or-later
"""The part without the Fillets below a Shell whose wall is as thick as those rounds, or thicker (model mania 2006: a 4 mm
Shell on 4 mm Fillets). Inside such a round the wall has a sharp corner, so the inside of the Shell is the inward offset of
the part without it. multishell._sharp_hollow takes rounds off the solid, but OpenCascade can only take off simple ones; the
tree still has the solid from before the Fillet. Switch ShellBeforeRounds."""
import FreeCAD as App


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellBeforeRounds", True)
    except Exception:
        return True


def _middle(edge):
    return edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)


def _outside(solid, edge):
    """Whether the edge is an outside corner of the solid; None when that can't be told."""
    import Part
    point, faces = _middle(edge), solid.ancestorsOfType(edge, Part.Face)
    if len(faces) != 2:
        return None
    one, two = [App.Vector(face.normalAt(*face.Surface.parameter(point))) for face in faces]
    if one.cross(two).Length < 1e-3:
        return None
    away = (one + two).normalize() * 1e-2       # out of the solid at an outside corner, into the open at an inside one
    side = (one - two).normalize() * 1e-2
    inside = [solid.isInside(point + step, 1e-7, True) for step in (side, side * -1)]
    if solid.isInside(point + away, 1e-7, True) or not solid.isInside(point - away, 1e-7, True) or inside[0] != inside[1]:
        return None
    return not inside[0]


def without(feature, t):
    """The solid below the Fillets right under this feature, with only those rounds that a wall of t leaves one inside:
    inside corners, and outside corners rounder than t. None when there is no such Fillet, or it can't be made."""
    rounds, below = [], feature
    while below is not None and (below.TypeId == "PartDesign::Fillet" or getattr(below, "Suppressed", False)):
        if not getattr(below, "Suppressed", False):     # a suppressed step hands on the solid below it
            rounds.insert(0, below)
        below = below.BaseFeature
    if not on() or below is None or not any(fillet.Radius.Value <= t + 1e-9 for fillet in rounds):
        return None
    if len(below.Shape.Solids) != 1:
        return None
    bare = below.Shape.Solids[0]
    dropped = False
    for fillet in rounds:
        base, names = fillet.Base
        radius = fillet.Radius.Value
        if fillet.UseAllEdges or not names or any(not name.startswith("Edge") for name in names):
            return None
        keep = []
        for name in names:
            edge = base.Shape.getElement(name)
            outside = _outside(base.Shape, edge)
            if outside is None:
                return None
            if outside and radius <= t + 1e-9:
                dropped = True
                continue
            here = [e for e in bare.Edges if all(e.distToShape(_vertex(edge, share))[0] < 1e-4 for share in (0.3, 0.5, 0.7))]
            if len(here) != 1:
                return None                     # it stands on a round that was left out
            keep.append(here[0])
        if keep:
            bare = bare.makeFillet(radius, keep)
            if not bare.isValid() or len(bare.Solids) != 1:
                return None
            bare = bare.Solids[0]
    return bare if dropped else None


def same_faces(bare, faces):
    """The flat faces of bare that these faces of the rounded solid are what is left of."""
    found = []
    for face in faces:
        if face.Surface.TypeId != "Part::GeomPlane":
            raise RuntimeError("an open face that isn't flat")
        u0, u1, v0, v1 = face.ParameterRange
        point, normal = face.valueAt(u0, v0), face.normalAt(0, 0)
        level = [g for g in bare.Faces if g.Surface.TypeId == "Part::GeomPlane" and g.normalAt(0, 0).dot(normal) > 1 - 1e-9
                 and abs((g.CenterOfMass - point).dot(normal)) < 1e-6 and g.common(face).Area > 0.99 * face.Area]
        if len(level) != 1:
            raise RuntimeError("an open face that isn't there before the Fillets")
        found.append(level[0])
    return found


def plain_shell(bare, faces, t):
    """FreeCAD's makeThickness, inward with round corners, with and without Intersection. None when neither is a solid."""
    from . import soundshape
    for across in (False, True):
        try:
            out = bare.makeThickness(faces, -t, 1e-3, across, False, 0, 0)
        except Exception:
            continue
        if len(out.Solids) == 1 and soundshape.whole(out) and 0 < out.Volume < bare.Volume * (1 - 1e-7):
            return out.Solids[0]
    return None


def _vertex(edge, share):
    import Part
    return Part.Vertex(edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * share))
