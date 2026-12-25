# SPDX-License-Identifier: LGPL-2.1-or-later
"""The 3D curves and sketches in a STEP or IGES file: "Export 3D Curve features" and "Export sketch entities".

FreeCAD writes a component as its body alone, so the curves and sketches of the parts inside an assembly were left
out. copies() gives them where each component stands. What a container (an assembly, App::Part or link group)
holds directly is written by FreeCAD in any case when the file keeps its levels: inside() finds those, and hidden()
keeps out the ones that are not asked for."""
import FreeCAD as App


def kind(o):
    """"curve" or "sketch" for a 3D curve feature or a sketch that is shown, else None. The construction lines that FreeWorks
    draws beside a shown sketch are "construction": nobody asks for those, so they are left out and out of sight."""
    from . import saveas, sketchcenterlines
    if o.isDerivedFrom("Sketcher::SketchObject"):
        return "sketch" if o.Visibility and o.Shape.Edges else None
    if not saveas._is_curve_feature(o):
        return None
    return "construction" if sketchcenterlines.is_companion(o) else "curve"


def _has_assembly(doc):
    return any(o.TypeId == "Assembly::AssemblyObject" for o in doc.Objects)


def in_body(body):
    """The sketches shown in a Body (a component that is cut in the assembly: those of its own part)."""
    from . import asmfeature
    return [o for o in getattr(asmfeature.source(body), "Group", None) or [] if kind(o) == "sketch"]


def beside(target, doc):
    """The curves and sketches of a part's file that stand beside what a component links to. doc: the file of the
    assembly. What stands beside a body in an assembly's file is the assembly's own."""
    from . import asmfeature, saveas
    target = asmfeature.source(target)
    if target.Document is doc or _has_assembly(target.Document) or not saveas._outside(target):
        return target, []
    return target, [o for o in target.Document.Objects if o is not target and kind(o) and saveas._outside(o)]


def inside(objs):
    """[(object, kind)]: the curves and sketches that FreeCAD writes with the containers in objs, whatever the options
    say. A sub-assembly holds a link to a sketch of its own file: the link is what shows it."""
    from . import saveas
    out, seen = [], set()

    def walk(o, depth):
        key = (o.Document.Name, o.Name)
        if key in seen or depth > 12:
            return
        seen.add(key)
        target = getattr(o, "LinkedObject", None) if o.isDerivedFrom("App::Link") else None
        if target is not None:
            end = o.getLinkedObject(True)
            if depth and end is not None and kind(end):
                out.append((o, kind(end)))
            else:
                walk(target[0] if isinstance(target, tuple) else target, depth + 1)
        elif o.TypeId in ("Assembly::AssemblyObject", "App::LinkGroup") or o.isDerivedFrom("App::Part"):
            for k in saveas._shown_in(o):
                walk(k, depth + 1)
        elif depth and kind(o):
            out.append((o, kind(o)))
    for o in objs:
        walk(o, 0)
    return out


class hidden:
    """with hidden(objs, kinds): the curves and sketches inside the containers in objs that are not of these kinds are
    out of sight while the file is written. That makes FreeCAD want a rebuild of the containers: taken back too."""

    def __init__(self, objs, kinds):
        self.found = [o for o, what in inside(objs) if what not in kinds]
        self.fresh = [o for doc in {o.Document.Name: o.Document for o in self.found}.values() for o in doc.Objects
                      if "Touched" not in o.State]

    def __enter__(self):
        for o in self.found:
            o.Visibility = False

    def __exit__(self, *_error):
        from . import scratchdoc
        for o in self.found:
            try:
                if scratchdoc.is_open(o.Document):
                    o.Visibility = True
            except ReferenceError:
                pass
        for o in self.fresh:
            try:
                if "Touched" in o.State:
                    o.purgeTouched()
            except ReferenceError:
                pass
        return False


def place(o, parent, grow):
    """The shape of o where it stands: parent is the place of what holds it, grow the matrix of a scaled link."""
    from . import saveas
    shape = o.Shape.copy()
    shape.Placement = parent.multiply(o.Placement)
    return shape if grow is None else saveas._scaled(shape, grow)


def copies(doc, found, owned, kinds):
    """One temporary object for each curve and sketch in found, [(object, shape, body copy it belongs to or None)]."""
    from . import saveas
    out, there = [], set()
    for o, shape, home in found:
        if kind(o) not in kinds:
            continue
        # two components of one file at one place (two bodies of a part): its loose sketches once
        b = shape.BoundBox
        key = (o.Document.Name, o.Name) + tuple(round(v, 6) + 0.0 for v in shape.Placement.toMatrix().A + (
            b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax))
        if key in there:
            continue
        there.add(key)
        t = doc.addObject("Part::FeaturePython", saveas.FLAT)
        owned.append((t.Name, t))
        saveas._UnitLinkProxy(t)
        if t.ViewObject is not None:
            t.ViewObject.Proxy = 0
        t.Shape = shape
        t.Label = o.Label
        saveas._FLAT_LABEL[id(t)] = (t, o.Label, o)
        out.append((t, home))
    return out
