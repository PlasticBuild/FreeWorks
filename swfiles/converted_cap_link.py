"""Bind verified converted profiles to the unique matching planar pocket rim."""
from math import sin

import Part
import Sketcher


def _unique(values):
    value, = values
    return value


def _match(sk, source):
    shape = source.Shape
    if not source.isValid() or not shape.isValid() or len(shape.Solids) != 2:
        raise ValueError('expected a valid split pocket')
    def close(a,b):
        return (a-b).Length < 1e-6
    world = sk.Placement.multVec
    geometry=sk.Geometry
    endpoints=[world(g.StartPoint) for g in geometry]+[world(g.EndPoint) for g in geometry]
    def same_curve(g,edge):
        if isinstance(g,Part.ArcOfCircle) and isinstance(edge.Curve,Part.Circle):
            return close(world(g.Center),edge.Curve.Center) and abs(g.Radius-edge.Curve.Radius)<1e-6
        return isinstance(g,Part.LineSegment) and isinstance(edge.Curve,Part.Line)

    def paths(g,edges):
        # A periodic seam may split one native arc into two kernel edges.
        start,end=world(g.StartPoint),world(g.EndPoint)

        options=[]
        for i,e in enumerate(edges):
            if not same_curve(g,e) or len(e.Vertexes)!=2:
                continue
            for p,q in (e.Vertexes,e.Vertexes[::-1]):
                if not close(p.Point,start):
                    continue
                if close(q.Point,end):
                    options.append((i,))
                elif isinstance(g,Part.ArcOfCircle):
                    for j,f in enumerate(edges):
                        if i!=j and same_curve(g,f) and len(f.Vertexes)==2 and any(
                                close(a.Point,q.Point) and close(b.Point,end)
                                for a,b in (f.Vertexes,f.Vertexes[::-1])):
                            options.append((i,j))
        if not options:
            return
        curve=g.toShape()
        for path in options:
            length=sum(edges[i].Length for i in path)
            if abs(length-curve.Length)>1e-6 or length<1e-6:
                continue
            mid=edges[path[0]].CenterOfMass*0
            for i in path:
                mid=mid+edges[i].CenterOfMass*(edges[i].Length/length)
            if close(mid,world(curve.CenterOfMass)):
                yield path

    candidates=[]
    for face in shape.Faces:
        if not isinstance(face.Surface,Part.Plane) or len(face.Wires)!=1:
            continue
        # The exact matcher below requires a vertex for every endpoint.
        # Reject an unrelated plane before enumerating any curve paths.
        normal=face.Surface.Axis
        vertices=[v.Point for v in face.Vertexes]
        if not vertices or any(abs((q-vertices[0]).dot(normal))>1e-6 for q in endpoints):
            continue
        if not all(any(close(pt,v) for v in vertices) for pt in endpoints):
            continue
        edges=face.Edges
        ids=[list(paths(g,edges)) for g in geometry]
        if all(len(a)==1 for a in ids) and sorted(i for a in ids for i in a[0])==list(range(len(edges))):
            candidates.append([edges[a[0][0]] for a in ids])
    return _unique(candidates)


def _signature(sk, source):
    import json
    return json.dumps([
        source.Name,
        [(obj.Name,list(names)) for obj,names in sk.ExternalGeometry],
        [(c.Type,c.First,c.FirstPos,c.Second,c.SecondPos) for c in sk.Constraints]
    ],separators=(',',':'))


def _require_slot_equations(slot):
    """Static dimensions can have the expected values after losing a formula."""
    sheet = slot.Document.getObject("Equations")
    if (sheet is None or getattr(slot, "FwSlotEquations", None) != sheet or sheet.TypeId != "Spreadsheet::Sheet"
            or not sheet.isValid() or sheet.getCellFromAlias("Cx") != "B1"
            or sheet.getCellFromAlias("SlotWidth") != "B2" or sheet not in slot.OutList):
        raise ValueError("Missing or ambiguous slot equation sheet")

    expected = {"D1": "Equations.SlotWidth", "D3": "Equations.Cx + Equations.SlotWidth / 2"}
    constraints = slot.Constraints
    if len(constraints) != 12 or [c.Name for c in constraints[8:]] != ["D1", "D2", "D3", "D4"]:
        raise ValueError("Slot dimensions have changed")
    paths = {}
    for index in (8, 10):
        name = constraints[index].Name
        paths["Constraints." + name] = name
        paths["Constraints[%d]" % index] = name
    seen = set()
    for path, formula in slot.ExpressionEngine:
        key = path[1:] if path.startswith(".") else path
        name = paths.get(key)
        if name is None or name in seen or formula != expected[name]:
            raise ValueError("Unverified slot dimension expression")
        seen.add(name)
    if seen != set(expected):
        raise ValueError("The slot width or center expression is missing")
    for index, name in ((8, "D1"), (10, "D3")):
        constraint = constraints[index]
        if not constraint.IsActive or not constraint.Driving:
            raise ValueError("Inactive slot dimension " + name)
    cx, width = sheet.get("B1"), sheet.get("B2")
    cx = float(getattr(cx, "Value", cx))
    width = float(getattr(width, "Value", width))
    if not (width > 0 and abs(constraints[8].Value - width) < 1e-7
            and abs(constraints[10].Value - (cx + width / 2)) < 1e-7):
        raise ValueError("Slot dimensions do not match their equations")


def _verify_slot_profile(sketch, slot):
    """Require both source links and the live formulas, even after reopening."""
    if not hasattr(sketch, "FwSlotProfile") and not hasattr(slot, "FwSlotEquations"):
        return
    if (getattr(sketch, "FwSlotProfile", None) != slot
            or slot.Document != sketch.Document or not slot.FullyConstrained):
        raise ValueError("The original slot profile is missing or was replaced")
    _require_slot_equations(slot)


def validate(sk):
    try:
        if sk.FwConvertedCap!='linked' or not sk.isValid() or not sk.FullyConstrained:
            return 'Converted profile unresolved'
        source=sk.FwConvertedSupport
        if source.Document != sk.Document or source.TypeId!='PartDesign::Pocket':
            return 'Converted profile support changed'
        profile = source.Profile
        if isinstance(profile, (tuple, list)):
            profile = profile[0]
        if not profile.isValid() or 'Touched' in profile.State:
            return 'The cut profile has an invalid or pending edit. Check its driving dimensions.'
        _verify_slot_profile(sk, profile)
        if not sk.ExternalGeometry or any(obj!=source for obj,names in sk.ExternalGeometry):
            return 'Converted profile references changed'
        live=_signature(sk,source)
        if hasattr(sk,'FwCapAssociation'):
            from .cap_association import proof
            if not sk.FwCapAssociation or proof(sk,source)!=sk.FwCapAssociation:
                return 'Converted profile geometry identity changed'
        if live!=sk.FwConvertedBindings:
            from .cap_association import recovered
            _match(sk,source)
            if recovered(sk,source,live,sk.FwConvertedBindings):
                return '' 
            return 'Converted profile bindings changed'
        _match(sk,source)
        return ''
    except Exception as exc:
        return 'Converted profile no longer matches its source rim ('+str(exc)+')'


def _size(shape):
    """Numbers that change with every change of a shape. (Its BoundBox changes by itself once the shape has been drawn.)"""
    solids, corners = shape.Solids, [v.Point for v in shape.Vertexes]
    # A hexagon or a ring of holes that is turned on its own middle keeps all the other numbers. When arcs between the same
    # corners change places, only the middles of the edges move.
    points = corners + [e.valueAt((e.FirstParameter+e.LastParameter)/2) for e in shape.Edges if not e.Degenerated]
    waves = [sum(sin(p.x*a+p.y*b+p.z*c) for p in points) for a, b, c in ((.71, .43, .29), (.37, -.83, .53), (-.59, .31, .67))]
    return [len(shape.Faces), len(shape.Edges), shape.Volume, shape.Area, shape.Length,
            *(sum(s.CenterOfMass[k]*s.Volume for s in solids) for k in range(3)),
            *(sum(p[k]**n for p in corners) for n in (1, 2) for k in range(3)), *waves]


def remember(sk, base):
    """What a profile that could not be linked was made from, as it was opened: base, a feature."""
    if base is None or base.Shape.isNull():
        return
    group = 'Imported dependencies'
    sk.addProperty('App::PropertyLink', 'FwConvertedFrom', group)
    sk.addProperty('App::PropertyFloatList', 'FwConvertedFromSize', group)
    sk.FwConvertedFrom, sk.FwConvertedFromSize = base, _size(base.Shape)
    for prop in ('FwConvertedFrom', 'FwConvertedFromSize'):
        sk.setEditorMode(prop, 1)


def as_opened(sk):
    """Is what an unlinked profile was made from still as it was opened? Then the profile still fits it."""
    base, was = getattr(sk, 'FwConvertedFrom', None), list(getattr(sk, 'FwConvertedFromSize', ()))
    if base is None or not base.isValid() or 'Touched' in base.State or base.Shape.isNull():
        return False
    now = _size(base.Shape)
    return len(now) == len(was) and all(abs(a-b) <= 1e-6*max(1.0, abs(b)) for a, b in zip(now, was))


def install(sk, source, before=None):
    """before: the last solid feature before the sketch, for a profile whose source isn't known."""
    _install(sk, source)
    if sk.FwConvertedCap != 'linked':
        remember(sk, source or before)


def _install(sk,source):
    group='Imported dependencies'
    sk.addProperty('App::PropertyString','FwConvertedCap',group)
    sk.addProperty('App::PropertyLink','FwConvertedSupport',group)
    sk.addProperty('App::PropertyString','FwConvertedBindings',group)
    sk.FwConvertedCap='unresolved'
    for prop in ('FwConvertedCap','FwConvertedSupport','FwConvertedBindings'):
        sk.setEditorMode(prop,1)
    if source is None or sk.ExternalGeometry or sk.ConstraintCount:
        return
    try:
        edges=_match(sk,source)
        shape=source.Shape
        cache={}
        def external(name):
            if name not in cache:
                sk.addExternal(source.Name,name)
                cache[name]=-3-len(cache)
            return cache[name]
        constraints=[]
        for i,(g,e) in enumerate(zip(sk.Geometry,edges)):
            for pos,p in enumerate([g.StartPoint,g.EndPoint],1):
                q=sk.Placement.multVec(p)
                j=_unique(k for k,v in enumerate(shape.Vertexes,1) if (v.Point-q).Length<1e-6)
                constraints.append(Sketcher.Constraint('Coincident',i,pos,external('Vertex%d'%j),1))
            if isinstance(g,Part.ArcOfCircle):
                j=_unique(k for k,v in enumerate(shape.Edges,1) if e.isSame(v))
                delta=g.EndPoint-g.StartPoint
                # The endpoints fix four degrees. Lock the remaining center coordinate
                # along the larger component of the perpendicular bisector.
                axis='Vertical' if abs(delta.y)>abs(delta.x) else 'Horizontal'
                constraints.append(Sketcher.Constraint(axis,i,3,external('Edge%d'%j),3))
        sk.addConstraint(constraints)
        if sk.solve()!=0:
            raise ValueError('external profile did not solve')
        slot = source.Profile
        if isinstance(slot, (tuple, list)):
            slot = slot[0]
        if hasattr(slot, "FwSlotEquations"):
            sk.addProperty("App::PropertyLink", "FwSlotProfile", group)
            sk.FwSlotProfile = slot
            sk.setEditorMode("FwSlotProfile", 1)
        sk.FwConvertedSupport=source
        sk.FwConvertedBindings=_signature(sk,source)
        sk.FwConvertedCap='linked'
        try:
            from .cap_association import proof
            initial=proof(sk,source)
        except Exception:
            return  # Keep strict legacy behavior when no proof can be established.
        sk.addProperty('App::PropertyString','FwCapAssociation',group)
        sk.FwCapAssociation=initial
        sk.setEditorMode('FwCapAssociation',1)
    except Exception as exc:
        # The installer only accepts a fresh sketch. Remove its provisional
        # constraints first, then external references in reverse index order.
        sk.FwConvertedSupport=None
        sk.FwConvertedBindings=''
        for i in reversed(range(sk.ConstraintCount)):
            sk.delConstraint(i)
        for i in reversed(range(sum(len(names) for obj,names in sk.ExternalGeometry))):
            sk.delExternal(i)
        sk.solve()
        import FreeCAD
        FreeCAD.Console.PrintWarning('Converted profile unresolved: '+str(exc)+'\n')


def paint_snapshot(sk):
    """Same-event hint only. None forbids reuse. Exports always call validate()."""
    try:
        source=sk.FwConvertedSupport
        slot = source.Profile
        if isinstance(slot, (tuple, list)):
            slot = slot[0]
        _verify_slot_profile(sk, slot)
        if not getattr(sk,'FwCapAssociation','') or not source:
            return None
        from .cap_association import proof
        current=proof(sk,source)
        if current!=sk.FwCapAssociation:
            return None
        pad,=[o for o in sk.InList if o.TypeId=='PartDesign::Pad' and o.Profile[0]==sk]
        states=tuple((obj.Name,tuple(obj.State),obj.Shape.hashCode(),tuple(obj.Placement.Base),
                      obj.Placement.Rotation.Q) for obj in (source,sk,pad))
        return (sk.FwConvertedCap,sk.FwConvertedBindings,_signature(sk,source),
                current,sk.FullyConstrained,states)
    except Exception:
        return None
