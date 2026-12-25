# SPDX-License-Identifier: LGPL-2.1-or-later
"""Trim/Extend: which piece of a crossed member stays, and the full flush miter.

Keep or discard. A boundary that crosses a member inside its length divides it in pieces. SolidWorks labels
each piece in the view with Keep or Discard. The page lists the pieces, and a click on one changes it. The first piece
that stays goes on as the member's body, each other one is a body of its own (wetrim: further piece). KeepPiece holds
{member: [piece, pieces]}, and KeepMore the same with a list of pieces where more than one stays (a FreeWorks that does
not know it keeps the first); a member that is no longer divided the same way goes back to the usual choice, the end
away from the boundary.

Full flush. Two members of different sizes cut at the bisector of their paths do not end on each other. The
full flush miter goes through the inner and the outer corner of the two profiles instead.
"""
import json

import FreeCAD as App

from . import wepick

V = App.Vector
KEEP, DISCARD = "Keep", "Discard"
MITERS = ("Angle Bisector", "Full Flush")
SHORT = 1.0         # mm: a shorter stub beyond the boundary is not a piece


def _fw_log(site, err):
    try:
        __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def add_props(obj, group):
    if "KeepPiece" in obj.PropertiesList:
        return
    obj.addProperty("App::PropertyString", "KeepPiece", group, "The piece kept of each crossed member (JSON)")
    obj.addProperty("App::PropertyString", "MiterTrim", group, "End Miter: Angle Bisector or Full Flush")
    obj.setEditorMode("KeepPiece", 2)
    obj.KeepPiece = "{}"
    obj.MiterTrim = MITERS[0]


def _read(obj, prop):
    try:
        return json.loads(getattr(obj, prop, "") or "{}")
    except Exception:
        return {}


def chosen(obj):
    """{member: [[the pieces that stay], pieces]}"""
    out = {ref: [[k], n] for ref, (k, n) in _read(obj, "KeepPiece").items()}
    for ref, (stay, n) in _read(obj, "KeepMore").items():
        if out.get(ref) == [stay[:1], n]:       # else an older FreeWorks chose another piece since
            out[ref] = [stay, n]
    return out


def choose(obj, ref, stay, count):
    if "KeepMore" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "KeepMore", obj.getGroupOfProperty("KeepPiece"),
                        "The pieces kept of each member that keeps more than one (JSON)")
        obj.setEditorMode("KeepMore", 2)
    one, more = _read(obj, "KeepPiece"), _read(obj, "KeepMore")
    one[ref] = [stay[0], count]
    more.pop(ref, None)
    if len(stay) > 1:
        more[ref] = [stay, count]
    obj.KeepPiece, obj.KeepMore = json.dumps(one), json.dumps(more)


# ---------------------------------------------------------------- a member's face as the boundary
def member_face(ref, face, body):
    """What the boundary keeps of a flat face picked on a member: the shapes are replaced at each rebuild."""
    n, p = face.normalAt(0, 0), face.CenterOfMass
    return wepick.keep({"kind": "face", "ref": ref, "normal": [n.x, n.y, n.z], "point": [p.x, p.y, p.z]}, body)


def crosses_path(doc, refs, normal):
    """True when a plane with this normal can cut one of the members: it does not run along its path."""
    from . import wetrim
    for ref in refs:
        body = wetrim.current_tip(doc, ref)
        if wetrim.base_of(body) is not None:
            p0, p1 = wetrim.line_at(body)
            if abs((p1 - p0).normalize().dot(normal)) > 1e-3:
                return True
    return not refs


def face_source(doc, b, tip):
    """(object, face name) of a face boundary."""
    if not b.get("ref"):
        return doc.getObject(b.get("obj", "")), b.get("sub", "")
    body = tip(b["ref"])
    if body is None:
        return None, ""
    b = wepick.now(b, body)
    n, p = V(*b["normal"]), V(*b["point"])
    sides = wepick.facing(body.Shape.Faces, n)
    found = [(abs((f.CenterOfMass - p).dot(n)) * 1000 + (f.CenterOfMass - p).Length, i)
             for i, f in enumerate(body.Shape.Faces) if any(f.isSame(g) for g in sides)]
    return (body, "Face%d" % (min(found)[1] + 1)) if found else (None, "")


# ---------------------------------------------------------------- pieces
def divide(doc, body, ref, boundary, tip):
    """(start, end, cuts) of a member along its path; cuts = [(into, out of, boundary index)], the boundaries
    that cross it inside its length, in path order."""
    from . import wetrim
    if wetrim.base_of(body) is None or body.Shape.isNull():
        return None
    p0, p1 = wetrim.line_at(body)
    u = p1 - p0
    path = u.Length
    u.normalize()
    along = [(v.Point - p0).dot(u) for v in body.Shape.Vertexes]
    # not past the path's ends: Allow extension lengthens a member through the boundary it is trimmed at
    lo, hi = max(min(along), 0.0), min(max(along), path)
    cuts = []
    for j, b in enumerate(boundary):
        if b.get("kind") == "body":
            other = tip(b["ref"])
            if other is None or b["ref"] == ref:
                continue
            # the whole line, not only the member: a path that starts inside a tube goes out through its wall
            back = other.Shape.BoundBox.DiagonalLength + (other.Shape.BoundBox.Center - p0).Length + 1.0
            start = p0 - u * back
            at = [t - back for t, _f in wetrim._hits(other.Shape, start, u, True)]
            if len(at) < 2:
                at = [t - back for t in _round_hits(other.Shape, start, u, 2 * back)]
        else:
            plane = wetrim.source_plane(*face_source(doc, b, tip))
            if plane is None or abs(plane[1].dot(u)) < 1e-9:
                continue
            at = [(plane[0] - p0).dot(plane[1]) / u.dot(plane[1])] * 2
        if len(at) >= 2 and min(at) > lo + SHORT and max(at) < hi - SHORT:
            cuts.append((min(at), max(at), j))
    return p0, u, lo, hi, sorted(cuts)


def _round_hits(shape, start, u, length):
    """Where the path goes into and out of a body without flat faces there (a pipe)."""
    import Part
    try:
        line = Part.makeLine(start, start + u * length)
        return [(v.Point - start).dot(u) for v in line.section(shape).Vertexes]
    except Exception as _fw_err:
        _fw_log("wetrimkeep.py:round", _fw_err)
        return []


def ends(obj_keep, ref, cuts):
    """[(piece, {boundary index: 1 when the path's end side goes, 0 when its start side goes})] of the pieces that stay,
    the first with 0 as its number: it is the member's body."""
    stay, count = (obj_keep or {}).get(ref) or (None, 0)
    if not stay or count != len(cuts) + 1:
        return []
    return [(k if n else 0, {j: 1 if pos >= k else 0 for pos, (_a, _b, j) in enumerate(cuts)})
            for n, k in enumerate(stay if isinstance(stay, list) else [stay])]


def rows(te, trimmed, boundary):
    """[(member, piece, pieces, length, kept, middle point)] of the members the boundaries divide."""
    from . import wetrim
    doc, out = te.Document, []

    def tip(ref):
        return wetrim.current_tip(doc, ref, te)
    want = chosen(te)
    for ref in trimmed:
        body = tip(ref)
        found = divide(doc, body, ref, boundary, tip) if body is not None else None
        if not found or not found[4]:
            continue
        p0, u, lo, hi, cuts = found
        spans = list(zip([lo] + [c[1] for c in cuts], [c[0] for c in cuts] + [hi]))
        pick = want.get(ref)
        if pick and pick[1] == len(spans):
            kept = pick[0]
        else:
            now = wetrim.current_tip(doc, ref)      # as trimmed: the piece it lies in
            at = [(v.Point - p0).dot(u) for v in now.Shape.Vertexes]
            middle = (min(at) + max(at)) / 2
            kept = [min(range(len(spans)), key=lambda k: abs(sum(spans[k]) / 2 - middle))]
        for k, (a, b) in enumerate(spans):
            out.append((ref, k, len(spans), b - a, k in kept, p0 + u * ((a + b) / 2)))
    return out


class Labels:
    """The pieces' numbers with Keep or Discard, in the view beside each piece."""

    def __init__(self):
        self.root = self.scene = None

    def show(self, found):
        self.clear()
        if not found:
            return
        try:
            import FreeCADGui as Gui
            from pivy import coin
            root = coin.SoAnnotation()
            for n, (_ref, _k, _count, _length, kept, at) in enumerate(found, 1):
                sep = coin.SoSeparator()
                colour = coin.SoBaseColor()
                colour.rgb = (0.0, 0.45, 0.1) if kept else (0.75, 0.1, 0.1)
                place = coin.SoTranslation()
                place.translation = tuple(at)
                font = coin.SoFont()
                font.size = 16
                text = coin.SoText2()
                text.string = "%d %s" % (n, KEEP if kept else DISCARD)
                text.justification = coin.SoText2.CENTER
                for node in (colour, place, font, text):
                    sep.addChild(node)
                root.addChild(sep)
            self.scene = Gui.ActiveDocument.ActiveView.getSceneGraph()
            self.scene.addChild(root)
            self.root = root
        except Exception as _fw_err:
            _fw_log("wetrimkeep.py:labels", _fw_err)

    def clear(self):
        if self.root is not None:
            try:
                self.scene.removeChild(self.root)
            except Exception as _fw_err:
                _fw_log("wetrimkeep.py:labels off", _fw_err)
        self.root = self.scene = None


# ---------------------------------------------------------------- full flush
def _width(body, p, v):
    """How far a member reaches from p along v, both ways: (least, most)."""
    from . import wetrim
    shape = wetrim.whole(body).copy()
    turn = App.Placement(V(), App.Rotation(v, V(0, 0, 1)))
    shape.Placement = turn * App.Placement(-p, App.Rotation()) * shape.Placement
    box = shape.BoundBox
    return box.ZMin, box.ZMax


def flush_plane(a, b, p, ua, ub):
    """(point, normal, corners) of the full flush miter of members a and b, whose paths leave the corner p
    along ua and ub; None when the profiles have no corner there."""
    k = ua.cross(ub)
    if k.Length < 1e-6:
        return None
    k.normalize()
    va, vb = k.cross(ua), ub.cross(k)       # square to each path, into the corner
    a0, a1 = _width(a, p, va)
    b0, b1 = _width(b, p, vb)

    def corner(da, db):
        # p + va da + ua s = p + vb db + ub t
        det = ua.dot(vb)
        s = (db - da * va.dot(vb)) / det
        return p + va * da + ua * s
    inner, outer = corner(a1, b1), corner(a0, b0)
    along = outer - inner
    if along.Length < 1e-6:
        return None
    n = along.cross(k).normalize()
    if n.dot(ua - ub) < 0:
        n = -n
    return inner, n, (inner, outer)
