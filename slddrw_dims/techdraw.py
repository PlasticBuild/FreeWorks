# SPDX-License-Identifier: LGPL-2.1-or-later
"""Turn decoded drawing dimensions into TechDraw dimensions on the opened views (FreeCAD side).

The drawing file names each dimension's value, kind, owning view and label point, but not (yet, in a
decoded form) which model edge it is attached to. So each dimension is attached to the projected
geometry of its view that has exactly that value, choosing the candidate closest to the label:
  radius / diameter: a circle or arc of that radius;
  linear: a straight edge of that length, else two vertices that far apart (aligned, horizontal or
          vertical, picked by where the label sits);
  angular: two straight edges at that angle.
A dimension with no matching geometry is shown as a text annotation with SOLIDWORKS's displayed text
at the label point, and listed in the warnings.
"""

import math

from . import exact

TOL_MM = 1e-3          # geometry match tolerance in model mm (values are stored to 1e-15 m)
TOL_RAD = 1e-6


def _as_text(d):
    """A dimension's text when the file keeps none: its value with what stands before and after it."""
    angle = d.get("kind") == "angular"
    value = "%.2f" % (math.degrees(d["value"]) if angle else d["value"] * 1000)
    return (d.get("prefix") or "") + value + ("<MOD-DEG>" if angle else "") + (d.get("suffix") or "")


def _past_end(exc):
    """TechDraw 1.1 ends both lists with ValueError("Wrong edge index" / "Wrong vertex index")."""
    return isinstance(exc, (IndexError, ValueError)) and "index" in str(exc).lower()


def _geometry(view):
    """(index, edge) for every edge of the view's projected geometry (EdgeN numbering).

    TechDraw 1.1 returns these at model size (not multiplied by the view scale), centred, Y up."""
    out = []
    i = 0
    while True:
        try:
            e = view.getEdgeByIndex(i)
        except Exception as exc:   # fidelity D2: only the end of the list stops quietly
            if _past_end(exc):
                break
            import FreeCAD as App
            App.Console.PrintWarning("Drawing dimensions: getEdgeByIndex(%d) failed on %s (%s); stopped there\n"
                                     % (i, view.Label, exc))
            break
        if e is None:
            break
        out.append((i, e))
        i += 1
    return out


def _vertices(view):
    out = []
    i = 0
    while True:
        try:
            v = view.getVertexByIndex(i)
        except Exception as exc:   # fidelity D2: only the end of the list stops quietly
            if _past_end(exc):
                break
            import FreeCAD as App
            App.Console.PrintWarning("Drawing dimensions: getVertexByIndex(%d) failed on %s (%s); stopped there\n"
                                     % (i, view.Label, exc))
            break
        if v is None:
            break
        out.append((i, v.Point))
        i += 1
    return out


def _page_offset(point, scale):
    """View geometry point (model mm about the view centre; getEdgeByIndex is not Y inverted in 1.1)
    -> page mm offset from the view centre."""
    return point.x * scale, point.y * scale


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _straight(e):
    c = e.Curve
    return type(c).__name__ in ("Line", "LineSegment")


def _candidates(d, geo, verts, scale, label):
    kind, want = d.get("kind"), d.get("value")
    if not want:
        return []
    want_mm = want * 1000 if kind != "angular" else want
    out = []
    if kind in ("diameter", "radius"):
        r_want = want_mm / 2 if kind == "diameter" else want_mm
        for i, e in geo:
            c = e.Curve
            if hasattr(c, "Radius") and abs(c.Radius - r_want) <= TOL_MM:
                centre = _page_offset(c.Center, scale)
                gap = abs(_dist(centre, label) - c.Radius * scale)
                out.append((gap, {"Diameter": "Diameter", "Radius": "Radius"}[kind.title()], ["Edge%d" % i]))
    elif kind == "linear":
        for i, e in geo:
            if _straight(e) and abs(e.Length - want_mm) <= TOL_MM:
                mid = _page_offset(e.valueAt(e.FirstParameter + 0.5 * (e.LastParameter - e.FirstParameter)), scale)
                a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point   # fidelity R3: horizontal / vertical as drawn
                typ = "DistanceX" if abs(a.y - b.y) < 1e-9 else "DistanceY" if abs(a.x - b.x) < 1e-9 else "Distance"
                out.append((_dist(mid, label), typ, ["Edge%d" % i]))
        if not out:
            pts = [(i, _page_offset(p, scale)) for i, p in verts]
            for a in range(len(pts)):
                for b in range(a + 1, len(pts)):
                    (ia, pa), (ib, pb) = pts[a], pts[b]
                    mid = ((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2)
                    dx, dy = abs(pa[0] - pb[0]) / scale, abs(pa[1] - pb[1]) / scale  # back to model mm
                    for typ, length in (("Distance", math.hypot(dx, dy)), ("DistanceX", dx), ("DistanceY", dy)):
                        if abs(length - want_mm) <= TOL_MM:
                            out.append((_dist(mid, label), typ, ["Vertex%d" % ia, "Vertex%d" % ib]))
    elif kind == "angular":
        lines = [(i, e) for i, e in geo if _straight(e)]
        for a in range(len(lines)):
            for b in range(a + 1, len(lines)):
                (ia, ea), (ib, eb) = lines[a], lines[b]
                da, db = ea.Curve.Direction, eb.Curve.Direction
                cos = max(-1.0, min(1.0, (da.x * db.x + da.y * db.y) / (math.hypot(da.x, da.y) * math.hypot(db.x, db.y))))
                ang = math.acos(cos)
                if min(abs(ang - want), abs(math.pi - ang - want)) <= TOL_RAD:
                    ends = [_page_offset(v.Point, scale) for v in ea.Vertexes] + [_page_offset(v.Point, scale) for v in eb.Vertexes]
                    # the corner the two edges meet at (closest end pair), scored by its distance to the label
                    shared, p, q = min((_dist(p, q), p, q) for p in ends[:2] for q in ends[2:])
                    corner = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
                    out.append((shared * 10 + _dist(corner, label), "Angle", ["Edge%d" % ia, "Edge%d" % ib]))
    out.sort(key=lambda c: c[0])
    return out


def _true_candidates(d, view, geo, scale, label):
    """Linear dimensions on a view that looks at its edges at a slant (an isometric view): SOLIDWORKS shows the
    edge's true length, which no projected edge has (drwcensus r7: W76 / W77 RD1 120 mm, drawn 97.98 mm). A model
    edge of the wanted length whose projection, moved like TechDraw's (about the shape's box centre), is a view
    edge -> (score, "Distance", [view edge], (source, [model edge])) for a "True" measure."""
    if d.get("kind") != "linear" or not d.get("value"):
        return []
    want_mm = d["value"] * 1000
    srcs = [o for o in (getattr(view, "Source", None) or []) if getattr(o, "Shape", None) is not None]
    if len(srcs) != 1 or srcs[0].Shape.isNull():
        return []
    src = srcs[0]
    shape = src.Shape
    X = view.XDirection
    Z = view.Direction
    if X.Length < 1e-12 or Z.Length < 1e-12:
        return []
    X = X.normalize() if hasattr(X, "normalize") else X
    Z = Z.normalize() if hasattr(Z, "normalize") else Z
    Y = Z.cross(X)
    c = shape.BoundBox.Center
    turn = math.radians(float(getattr(getattr(view, "Rotation", 0), "Value", getattr(view, "Rotation", 0)) or 0))
    ct, st = math.cos(turn), math.sin(turn)

    def proj(p):   # model point -> view geometry (TechDraw turns a rotated view's geometry, counter-clockwise)
        u, v = (p - c).dot(X), (p - c).dot(Y)
        return (u * ct - v * st, u * st + v * ct)
    out = []
    for j, m in enumerate(shape.Edges):
        if m.Degenerated or type(m.Curve).__name__ not in ("Line", "LineSegment") or abs(m.Length - want_mm) > TOL_MM:
            continue
        a3, b3 = proj(m.Vertexes[0].Point), proj(m.Vertexes[-1].Point)
        if _dist(a3, b3) < 1e-6 or abs(_dist(a3, b3) - want_mm) <= TOL_MM:
            continue   # end-on, or not slanted (the projected match above already handles it)
        for i, e in geo:
            if not _straight(e):
                continue
            a2, b2 = (e.Vertexes[0].Point.x, e.Vertexes[0].Point.y), (e.Vertexes[-1].Point.x, e.Vertexes[-1].Point.y)
            if (_dist(a2, a3) <= TOL_MM and _dist(b2, b3) <= TOL_MM) or (_dist(a2, b3) <= TOL_MM and _dist(b2, a3) <= TOL_MM):
                mid = _page_offset(e.valueAt(e.FirstParameter + 0.5 * (e.LastParameter - e.FirstParameter)), scale)
                out.append((_dist(mid, label), "Distance", ["Edge%d" % i], (src, ["Edge%d" % (j + 1)])))
    out.sort(key=lambda c: c[0])
    return out


TOL_NONE, TOL_BILATERAL, TOL_LIMIT, TOL_SYMMETRIC = 0, 2, 3, 4   # moDimTolerance_c type (drw-dimtol witnesses)
TOL_BASIC, TOL_FIT_LIMITS, TOL_FIT_ONLY = 1, 8, 9                # as SOLIDWORKS's API numbers them (swTolType_e)


def _limits_stacked():
    """limitdims r1: switch Mod/FreeWorks/SolidWorksFiles DrawingLimitDimsStacked (on): a limit dimension shows its two
    limits stacked, upper over lower, with no nominal value, as SOLIDWORKS draws it. Off: plus / minus, as before."""
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "DrawingLimitDimsStacked", True)
    except Exception:
        return True


def _limit_spec(dim):
    """The number format the limits are written with: the dimension's own value format ("%.2w": the document's
    units and the reader's precision), unsigned."""
    import re
    m = re.search(r"%[-+ #0]*(\d*)\.?(\d*)([wf])", dim.FormatSpec or "")
    return "%%.%s%s" % (m.group(2) or "2", m.group(3)) if m else "%.2w"


def _fixed_places(dim, symmetric=False):
    """drwunits r2: a toleranced dimension keeps its trailing zeros as SOLIDWORKS draws them (4.70, +0.01, -0.00):
    TechDraw's "w" format drops them ("-0"), "f" keeps them. Value and both tolerances take the value's places.
    Switch Mod/FreeWorks/SolidWorksFiles DimensionFixedPlaces (on)."""
    import re
    try:
        import FreeCAD as App
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
                "DimensionFixedPlaces", True):
            return
    except Exception:
        pass
    m = re.search(r"%([-+ #0]*)(\d*)\.(\d+)w", dim.FormatSpec or "")
    if m is None:
        return
    places = m.group(3)
    dim.FormatSpec = dim.FormatSpec[:m.start()] + "%" + m.group(1) + m.group(2) + "." + places + "f" + dim.FormatSpec[m.end():]
    sign = "" if symmetric else "+"           # symmetric: TechDraw writes the plus-minus sign itself
    dim.FormatSpecOverTolerance = "%" + sign + "." + places + "f"
    dim.FormatSpecUnderTolerance = "%" + sign + "." + places + "f"


def _tolerance(dim, d, warnings):
    """The dimension's tolerance from its moDimTolerance_c record (slddrw_dims.dims): bilateral and symmetric
    as TechDraw's over / under tolerance. A limit dimension: its upper and lower limits stacked in the tolerance's
    place with the nominal value left out (limitdims r1; TechDraw has no limit style), or with the switch off shown
    as plus / minus with a warning. Values in metres (radians for an angle); a removed tolerance (type 0) is not
    shown."""
    t = d["tolerance"]
    kind = t.get("type")
    if kind == TOL_BASIC:
        dim.TheoreticalExact = True
    if kind in (TOL_FIT_LIMITS, TOL_FIT_ONLY):          # "69.00 h8" with its two limits written small
        if d.get("limits"):
            dim.EqualTolerance = False
            dim.OverTolerance, dim.UnderTolerance = t["plus"] * 1000, t["minus"] * 1000
            dim.ArbitraryTolerances = True              # first, then the texts (TechDraw warns on a text without a format)
            dim.FormatSpecOverTolerance, dim.FormatSpecUnderTolerance = d["limits"]
            return
        kind = TOL_BILATERAL
    if kind not in (TOL_BILATERAL, TOL_LIMIT, TOL_SYMMETRIC):
        return
    k = 180.0 / math.pi if d.get("kind") == "angular" else 1000.0
    if kind == TOL_LIMIT and _limits_stacked():
        try:
            v = d["value"] * k          # the file's nominal (the edge was matched by it)
            spec = _limit_spec(dim)
            # numeric formats first, then the values (TechDraw warns on a value it cannot format)
            dim.ArbitraryTolerances = False
            dim.FormatSpecOverTolerance = spec
            dim.FormatSpecUnderTolerance = spec
            dim.EqualTolerance = False
            dim.OverTolerance = v + t["plus"] * k
            dim.UnderTolerance = v + t["minus"] * k
            dim.Arbitrary = True        # no nominal value: only the two limits show
            dim.FormatSpec = ""
            d["limit_stacked"] = True
            return
        except Exception as exc:
            warnings.append("Dimension %s: its limits are not shown stacked (%s)" % (d.get("name"), exc))
    try:
        _fixed_places(dim, kind == TOL_SYMMETRIC)
        if kind == TOL_SYMMETRIC:
            dim.EqualTolerance = True
            dim.OverTolerance = abs(t["plus"]) * k
        else:
            dim.EqualTolerance = False
            dim.OverTolerance = t["plus"] * k
            dim.UnderTolerance = t["minus"] * k
    except Exception as exc:
        warnings.append("Dimension %s: its tolerance is not shown (%s)" % (d.get("name"), exc))
        return
    if kind == TOL_LIMIT:
        unit = "\u00b0" if k != 1000.0 else " mm"
        try:
            v = d["value"] * k
            limits = " (%.2f%s to %.2f%s)" % (v + t["minus"] * k, unit, v + t["plus"] * k, unit)
        except (KeyError, TypeError):
            limits = ""
        warnings.append("Dimension %s: a limit dimension%s is shown as a value with plus / minus tolerance"
                        % (d.get("name"), limits))


def _custom_prefix(d):
    """A prefix other than the kind's own (none, "R", the diameter sign)."""
    return (d.get("prefix") or "") not in ("", "R", "<MOD-DIAM>")


def _extra_text(dim, d, warnings):
    """The dimension's own text around its value (" TYP" after it, "NOTE" above, "THRU" below): kept in TechDraw's
    format string around the value, on one line (TechDraw's formatted text ends at a line break, which loses the
    value): above + value + suffix + below. '%' in them is doubled so the format string keeps one value field."""
    shown = {k: exact.symbols(d.get(k)) for k in ("prefix", "suffix", "above", "below")}
    if d.get("limit_stacked"):
        # limitdims r1: no value field (the limits stand where the tolerance goes); the texts as they are, on one
        # line (an Arbitrary format is shown as written)
        pre = shown["prefix"] if _custom_prefix(d) else ""
        text = " ".join(x for x in (shown["above"], pre + shown["suffix"], shown["below"]) if x.strip())
        try:
            dim.FormatSpec = text
        except Exception as exc:
            warnings.append("Dimension %s: its text %r is not shown (%s)" % (d.get("name"), d.get("text"), exc))
        return
    spec = dim.FormatSpec or "%.2f"
    esc = lambda t: t.replace("%", "%%")
    if _custom_prefix(d):   # SOLIDWORKS's prefix replaces the default symbol ("2X 0.39", no diameter sign)
        spec = esc(shown["prefix"]) + spec[spec.find("%"):]
    text = spec + esc(shown["suffix"])
    if shown["above"]:
        text = esc(shown["above"]) + " " + text
    if shown["below"]:
        text = text + " " + esc(shown["below"])
    try:
        dim.FormatSpec = text
    except Exception as exc:
        warnings.append("Dimension %s: its text %r is not shown (%s)" % (d.get("name"), d.get("text"), exc))


def place(doc, layout, views, warnings):
    """Create TechDraw dimensions for layout["dimensions"] on the views made by the drawing bridge.

    views: owning view name -> TechDraw::DrawViewPart. Sets d["object"] (and d["attached"]) per dimension.
    """
    dims = layout.get("dimensions") or []
    if not dims:
        return 0
    from swfiles.slddrw.walked import unknown_code
    doc.recompute()
    made = 0
    cache = {}
    usual = exact.habit(dims)
    rows = {}
    for d in dims:
        if d.get("row"):
            rows.setdefault((d.get("view"), d["row"], d.get("hide")), []).append(d)
    for d in dims:
        if d.get("object"):             # (one of a row of ordinates that is shown already)
            continue
        view = views.get(d.get("view"))
        if view is None:
            warnings.append("Dimension %s: its view %r is not open" % (d.get("name"), d.get("view")))
            continue
        if view.Name not in cache:
            cache[view.Name] = (_geometry(view), _vertices(view))
        geo, verts = cache[view.Name]
        scale = view.getScale() if hasattr(view, "getScale") else float(view.Scale)
        lx, ly = d["text_xy"]
        label = (lx * 1000 - view.X.Value, ly * 1000 - view.Y.Value)
        page = next((o for o in view.InList if o.TypeId == "TechDraw::DrawPage"), None)
        if page is None:        # (FreeCAD 26.3's findParentPage crashes for a view on no page)
            warnings.append("Dimension %s: its view %r is not open" % (d.get("name"), d.get("view")))
            continue
        row = rows.pop((d.get("view"), d.get("row"), d.get("hide")), None)
        together = exact.ordinates(page, view, row, verts, scale) if row else None
        if together is not None:
            for e in row:
                e["object"], e["attached"] = together.Name, []
            made += len(row)
            continue
        known = exact.find(view, d, geo, verts, scale, label) if not d.get("row") else None
        if known:
            cache[view.Name] = (geo, _vertices(view))       # (it may have got a point of its own)
        cands = [(0.0, *known)] if known else _candidates(d, geo, verts, scale, label) if not d.get("row") else []
        if not cands and d.get("kind") in ("radius", "diameter") and _custom_prefix(d):
            # a radial dimension whose prefix SOLIDWORKS replaced ("2X " for "<MOD-DIAM>"): its kind came from the
            # prefix, so the other one is tried
            other = dict(d, kind="diameter" if d["kind"] == "radius" else "radius")
            cands = _candidates(other, geo, verts, scale, label)
            if cands:
                d["kind"] = other["kind"]
        true3d = None
        if not cands:
            slanted = _true_candidates(d, view, geo, scale, label)
            if slanted:
                cands = [c[:3] for c in slanted]
                true3d = slanted[0][3]
        sign = exact.chamfer(page, view, d, scale) if not cands else None
        if sign is not None:
            sign.Label = d.get("full_name") or d.get("name") or sign.Label
            d["object"], d["attached"] = sign.Name, [sign.SWChamferEdges]
            made += 1
            continue
        if not cands:
            note = doc.addObject("TechDraw::DrawViewAnnotation", "DimensionText")
            note.Label = "%s (not attached)" % d.get("name")
            note.Text = exact.symbols(d.get("text") or _as_text(d)).split("\n")
            page.addView(note)
            note.X, note.Y = lx * 1000, ly * 1000
            d["object"], d["attached"] = note.Name, False
            warnings.append(("Dimension %s (%s %s) in %s had lost its edge in SOLIDWORKS already; shown as text" if d.get("dangling")
                             else "Dimension %s (%s %s) found no matching edge in %s; shown as text")
                            % (d.get("name"), d.get("kind"), d.get("text"), d.get("view")))
            continue
        _, typ, subs = cands[0]
        dim = doc.addObject("TechDraw::DrawViewDimension", "Dimension")
        dim.Type = typ
        dim.MeasureType = "Projected"
        dim.References2D = [(view, subs)]
        if true3d is not None:   # the model edge's own length (an isometric view's slanted edge)
            dim.References3D = [true3d]
            dim.MeasureType = "True"
        dim.Label = d.get("full_name") or d.get("name") or dim.Label
        if d.get("full_name") and not d.get("driven"):      # the model's own dimension: black (one added on the sheet: gray)
            dim.addProperty("App::PropertyString", "SWModelItem", "FreeCAD", "the model dimension it shows")
            dim.SWModelItem = d["full_name"]
        page.addView(dim)
        dim.X, dim.Y = label
        d["object"], d["attached"] = dim.Name, subs
        if "ends" in d:
            exact.dress(dim, d, usual)
            exact.arrows(dim, d, scale)
            exact.on_its_line(dim, d)
        if d.get("tolerance"):
            _tolerance(dim, d, warnings)
        if ("ends" not in d or d.get("limit_stacked")) and (d.get("suffix") or d.get("above") or d.get("below")
                                                            or _custom_prefix(d)):
            _extra_text(dim, d, warnings)
        if any(unknown_code(d.get(k)) for k in ("prefix", "suffix", "above", "below")):
            d["lost_code"] = True           # (its text is not written back: dimtextsave)
        made += 1
    doc.recompute()
    return made
