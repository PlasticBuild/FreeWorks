"""The right element names for bodies that touch each other.

FreeCAD 26.3 names a compound by counting: the edges of the first shape, then those of the second, and so on. Where two
bodies share a face (after Split), it counts the shared edges twice and the compound holds them once, so most edges and
faces of the second body get the name of another one. A fillet there went to another hole, without a message, when the
part changed. BOPTools' SplitAPI makes such a compound itself when it cuts one solid.

compound() and split() take the place of Part.makeCompound() and SplitAPI.slice() for bodies. The order of the elements
(Edge1, Edge2) stays the same. Bodies that don't touch get exactly what makeCompound gives.
"""
import Part

MARK = "BDY"        # at the end of each corrected name: a part saved before has the same names on the wrong elements


def _named(shapes):
    out = Part.Compound([])
    for shape in shapes:
        out.add(shape)
    out.ElementMap = {}
    for shape in shapes:
        out.mapSubElement(shape, MARK)      # one after the other: a list of them is counted again
    return out


def compound(shapes):
    """Part.makeCompound(shapes)."""
    shapes = list(shapes)
    whole = Part.makeCompound(shapes)
    if whole.countElement("Vertex") == sum(s.countElement("Vertex") for s in shapes) or not whole.ElementMapSize:
        return whole
    return _named(shapes)


def split(shape, tools, *tolerance):
    """The solids that tools (faces, shells) cut shape into, as SplitAPI.slice(shape, tools, "Split").Solids."""
    from BOPTools import SplitAPI
    if shape.ShapeType != "Compound":
        shape = Part.makeCompound([shape])      # one source shape: the pieces come back in the compound of the cut itself
    solids = SplitAPI.slice(shape, tools, "Split", *tolerance).Solids
    return [_named([s]).Solids[0] if s.ElementMapSize else s for s in solids]
