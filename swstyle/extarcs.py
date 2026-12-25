# SPDX-License-Identifier: LGPL-2.1-or-later
"""An arc that a sketch takes from the part stands in its right place after the file is opened.

FreeCAD 26.3 saves where such an arc begins on its circle as an angle from a direction it works out from the
sketch's normal. The normal it works with is off by 0.0000000000000002 on the Front plane and on many faces; the
file has it rounded. Read back, the direction can be another one, and the arc stands a quarter turn away, with
everything tied to its ends, as soon as the sketch is edited. A rebuild of the sketch puts the arc back, so only
the time between opening and the next rebuild is wrong, but that is when the sketch is edited.

Each arc and ellipse a sketch has taken is compared with the edge it was taken from. One that does not lie on it, and
does after a quarter, half or three-quarter turn, is turned. Nothing else in the sketch is touched, and the
part is not marked as changed. Switch SketchArcsOnOpen, on by default.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import math

import FreeCAD as App

KINDS = ("ArcOfCircle", "ArcOfEllipse", "Ellipse")     # a whole circle looks the same however it is turned
FIRST = 2               # ExternalGeo starts with the sketch's two axes
SAMPLES = 5


def _points(edge, back):
    """Points along an edge of the part, end to end, in the sketch's plane."""
    a, b = edge.ParameterRange
    points = [back.multVec(edge.valueAt(a + (b - a) * i / (SAMPLES - 1.0))) for i in range(SAMPLES)]
    return [App.Vector(p.x, p.y, 0.0) for p in points]


def _name(obj, sub):
    """The name a sketch keeps a taken curve under: the object's, and the element's own when it has one."""
    short = sub.split(".")[-1]
    own = obj.Shape.getElementMappedName(short)
    own = own[0] if isinstance(own, (tuple, list)) else own
    if own and own != short and not own.startswith(";"):
        own = ";" + own
    return "%s.%s" % (obj.Name, own or short)


def _taken(sk, curves):
    """The edges each curve may have been taken from: one where that is known, or all of one face; none when it is not
    known. The curves of one reference follow each other and carry its name. The references can stand in another
    order than the curves (persistrefs puts a lost one back at the end), so they are paired by name; the order only
    counts for those whose name is new since the last rebuild."""
    links = {}
    for obj, subs in sk.ExternalGeometry:
        for sub in (subs if isinstance(subs, (tuple, list)) else (subs,)):
            links[_name(obj, sub)] = (obj, sub)
    groups, last = [], None
    for curve in curves:
        ref = curve.getExtensionOfType("Sketcher::ExternalGeometryExtension").Ref
        if ref != last:
            groups.append((ref, []))
            last = ref
        groups[-1][1].append(curve)
    known = {ref for ref, _group in groups}
    left = [links[name] for name in links if name not in known]
    if len(left) != sum(ref not in links for ref in known):
        left = []
    back = sk.Placement.inverse()
    out = []
    for ref, group in groups:
        link = links.get(ref) or (left.pop(0) if left else None)
        if link is None:
            out += [[]] * len(group)
            continue
        edges = [_points(edge, back) for edge in link[0].Shape.getElement(link[1].split(".")[-1]).Edges]
        out += [([edges[i]] if len(edges) == len(group) else edges) for i in range(len(group))]
    return out


def _lies_on(curve, edges):
    """The curve covers one of the edges, end to end."""
    import Part
    shape = curve.toShape()
    near = 1e-4 + 1e-6 * shape.BoundBox.DiagonalLength
    return any(all(Part.Vertex(p).distToShape(shape)[0] <= near for p in points) for points in edges)


def put_right(sk):
    """Turns the arcs of one sketch that were read back turned; how many it turned."""
    curves = sk.ExternalGeo
    taken = curves[FIRST:]
    if not any(type(c).__name__ in KINDS for c in taken):
        return 0
    turned = 0
    for curve, edges in zip(taken, _taken(sk, taken)):
        if type(curve).__name__ not in KINDS or not edges or _lies_on(curve, edges):
            continue
        was = curve.AngleXU
        fits = []
        for quarter in (1, -1, 2):
            curve.AngleXU = was + quarter * math.pi / 2
            if _lies_on(curve, edges):
                fits.append(curve.AngleXU)
        curve.AngleXU = fits[0] if len(fits) == 1 else was
        turned += len(fits) == 1
    if turned:
        marked = "Touched" in sk.State
        sk.ExternalGeo = curves
        if not marked:
            sk.purgeTouched()
    return turned


def restored(doc):
    if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SketchArcsOnOpen", True):
        return
    gui = None
    if App.GuiUp:
        import FreeCADGui
        gui = FreeCADGui.getDocument(doc.Name)
        was = gui.Modified
    for sk in doc.findObjects("Sketcher::SketchObject"):
        try:
            if put_right(sk) and gui is not None and not was:
                gui.Modified = False
        except Exception as _fw_err:
            _fw_log("extarcs.py:sketch", _fw_err)


def install():
    from . import restorehook
    restorehook.on_restored(restored)
