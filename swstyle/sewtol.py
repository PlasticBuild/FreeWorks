"""Sewing faces with a gap tolerance.

FreeCAD 1.1's Shape.sewShape(tol) ignores the tolerance it is given and always sews at 1e-6 mm, so faces that
are 1e-4 mm apart stay apart. sewn() keeps sewShape's own result when that already closes everything, and
otherwise joins the faces by a fuzzy fuse (fuse with the tolerance), then a plain sewShape.
"""
import bisect
import re

import FreeCAD as App
import Part

from . import picknumbers, picktrail


def _free(shape):
    """How many open edges shape has (a seam, which one face holds twice, is not open)."""
    n = 0
    for e in shape.Edges:
        owners = shape.ancestorsOfType(e, Part.Face)
        if len(owners) != 1:
            continue
        try:
            if e.isSeam(owners[0]):
                continue
        except Exception:
            pass
        n += 1
    return n


_INNER = re.compile(r"(Face|Edge|Vertex)[0-9]+(;(?!:H)[^;]*)*(;:H(?![-0-9a-f])|$)")


def _inner(name):
    """The name starts from "Edge3" and doesn't say of what."""
    while "(" in name:
        less = re.sub(r"\([^()]*\)", "", name)
        if less == name:
            break
        name = less
    return _INNER.match(name) is not None


def _table(shape, of):
    """The document's table of long names, which the names of shape point to. A compound doesn't know it, its parts
    (of) do; else it is the one of the document that is being rebuilt."""
    for sh in [shape] + list(of):
        if sh.Hasher is not None:
            return sh.Hasher
    doc = App.ActiveDocument
    if doc is None or not doc.Recomputing:
        return None
    return next((o.Shape.Hasher for o in doc.Objects if getattr(o, "Shape", None) is not None and o.Shape.Hasher), None)


def _names(shape, of, fresh=()):
    """{kind: [(how the element looks, its name, the name's entries in the table)]} of a shape. None when an element
    has no name, or goes by a number inside the feature ("the 3rd edge of the 2nd piece"): pieces come and go.
    fresh: its last faces, which the feature closes a hole with. They have no name yet, and get none."""
    table, out = _table(shape, of), {}
    for kind in picknumbers.KINDS:
        rows = out[kind] = []
        named = shape.countElement(kind) - sum(f.countElement(kind) for f in fresh)
        for i, look in enumerate(picknumbers._looks_of(shape, kind)[:named], 1):
            name, ids = shape.getElementMappedName("%s%d" % (kind, i), True) or ("", ())
            if not name or (ids and table is None) or _inner(picktrail.expand(table, name)):
                return None
            rows.append((look, name, [table.getID(x) for x in ids]))
    return out


def _named(shape, was, mark):
    """shape with the names (_names) of the elements that are where its own are. mark: also when FreeCAD's own are right."""
    names, near = [], max(shape.BoundBox.DiagonalLength, 1.0) * 1e-5
    for kind, rows in was.items():
        order = sorted((picknumbers._along(r[0]), i) for i, r in enumerate(rows))
        places, used = [x[0] for x in order], set()
        for j, look in enumerate(picknumbers._looks_of(shape, kind), 1):
            at = picknumbers._along(look)
            like = order[bisect.bisect_left(places, at - near * 2):bisect.bisect_right(places, at + near * 2)]
            hit = min((i for _place, i in like if i not in used and picknumbers._same(rows[i][0], look, near)), default=None)
            if hit is not None:
                used.add(hit)
                names.append(("%s%d" % (kind, j),) + rows[hit][1:])
    if not mark and all(shape.getElementMappedName(element) == name for element, name, _ids in names):
        return shape
    # SEW: in a file from before, the same names are on the wrong elements, and must not be taken for these
    names = [(element, name + ";SEW", ids) for element, name, ids in names]
    shape.ElementMap = {name: element for element, name, _ids in names}
    for element, name, ids in names:
        if ids and shape.ElementMapSize:    # FreeCAD takes the next one only once it was asked for something
            shape.setElementName(element, name, overwrite=True, sid=tuple(ids))
    return shape


def sew(shape, *tolerance, of=(), fresh=()):
    """shape.sewShape() without wrong element names. FreeCAD numbers the edges anew here and leaves the names by number:
    the rim of one hole then goes by the name of the next one's, and a pick on it follows the wrong hole. Put right
    when every element had a name; else all are taken away, and a pick is looked for by its number and place.
    of: the faces a compound was made from; fresh: see _names."""
    was, edges = None, shape.countElement("Edge")
    if shape.ElementMapSize:
        try:
            was = _names(shape, of, fresh)
        except Exception as err:
            App.Console.PrintLog("FreeCAD sewtol.py:names: %s\n" % err)
    shape.sewShape(*tolerance)
    try:
        if was is not None:
            return _named(shape, was, shape.countElement("Edge") != edges)
    except Exception as err:
        App.Console.PrintLog("FreeCAD sewtol.py:sew: %s\n" % err)
    if shape.ElementMapSize:
        shape.Hasher = None     # with the table still on it, FreeCAD empties that for the whole document when a feature gets the shape
        shape.ElementMap = {}
    return shape


def joined(faces, *tolerance, fresh=()):
    """The faces (and the new ones the feature closes holes with, fresh) sewn into one shape, see sew(). Copies: a
    compound of faces that share edges counts such an edge once for each of them, and most edges get the name of
    another one there."""
    faces, fresh = list(faces), list(fresh)
    return sew(Part.makeCompound([f.copy() for f in faces + fresh]), *tolerance, of=faces, fresh=fresh)


def _plain(faces):
    try:
        return joined(faces)
    except Exception:
        return Part.makeCompound([f.copy() for f in faces])


def _tidy(shape, faces):
    """A Shell when the result is one shell holding every face (as sewShape gives), else a compound."""
    shells = shape.Shells
    if len(shells) == 1 and len(shells[0].Faces) == len(shape.Faces):
        return shells[0]
    return shape


def sewn(shape_or_faces, tol=1e-6, ends=None):
    """The faces sewn across gaps up to tol, as a Shell or a compound of shells and loose faces.
    ends: asked with (faces, tol) before the boolean that closes the gaps. False: that would never end, and they stay as they are."""
    faces = list(shape_or_faces.Faces) if hasattr(shape_or_faces, "Faces") else list(shape_or_faces)
    if not faces:
        return Part.makeCompound([])
    plain = _plain(faces)
    if len(faces) < 2 or tol <= 1e-6:
        return _tidy(plain, faces)
    free0 = _free(plain)
    if free0 == 0 or ends is not None and not ends(faces, tol):
        return _tidy(plain, faces)
    try:
        fused = faces[0].copy().fuse([f.copy() for f in faces[1:]], tol)
        fused = Part.makeCompound(fused.Faces) if fused.ShapeType not in ("Shell", "Compound") else fused
        fused = sew(fused, of=faces)
    except Exception:
        return _tidy(plain, faces)
    if fused.Faces and _free(fused) < free0:
        return _tidy(fused, faces)
    return _tidy(plain, faces)
