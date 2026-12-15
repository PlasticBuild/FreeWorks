# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks look for the preview of a sketch feature being made or edited.

SolidWorks draws the new material as a see-through pale yellow body with thin yellow edges, keeps
the sketch drawn over it, including construction curves, and offers a grey drag arrow for the depth. FreeCAD 1.1
draws a green body with thick edges, hides the sketch, and shows red drag handles.

- Colours, see-through amount and edge width are FreeCAD 1.1 style parameters; they are given
  SolidWorks values in Themes/UserParameters, unless the person set a value of their own there.
- While an Extrude, Cut, Revolve or Groove is in edit, the sketch's lines and end points are drawn
  in SolidWorks' sketch blue over the preview (an overlay; the sketch itself is not changed).
"""
from . import editobj

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

try:
    from pivy import coin
except ImportError:     # no Coin bindings: the colours still apply
    coin = None

USER_PARAMETERS = "User parameter:BaseApp/Preferences/Themes/UserParameters"
OURS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/PreviewStyle"
STYLE = {
    "PreviewAdditiveColor": "#bfbfa9" if tuple(map(int, App.Version()[:2])) >= (26, 3) else "#f2ec8a",
    "PreviewShapeOpacity": "0.5",
    "PreviewLineWidth": "1",
    "LinearGizmoBaseColor": "#8a8a8a",
    "LinearGizmoActiveColor": "#f5c800",
    "RotationGizmoBaseColor": "#8a8a8a",
    "RotationGizmoActiveColor": "#f5c800",
}
SKETCH_BLUE = (0.30, 0.65, 1.0)
SKETCH_FEATURES = {"PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Revolution", "PartDesign::Groove"}


def style_parameters():
    """Write SolidWorks values for every style parameter the person has not set themselves."""
    user = App.ParamGet(USER_PARAMETERS)
    ours = App.ParamGet(OURS)
    for name, value in STYLE.items():
        current = user.GetString(name, "")
        if current and current != ours.GetString(name, ""):
            continue    # a value of the person's own
        user.SetString(name, value)
        ours.SetString(name, value)


def _late_node():
    """FreeCAD's own So3DAnnotation: drawn in the pass after everything, where FreeCAD 1.1 draws its
    preview; added after the preview it is drawn over it. A plain SoAnnotation otherwise."""
    try:
        node = coin.SoType.fromName(coin.SbName("So3DAnnotation")).createInstance()
        if node is not None:
            node = coin.cast(node, "SoSeparator")
            if node is not None:
                return node
    except Exception as _fw_err:
        _fw_log("previewstyle.py:71", _fw_err)
    return coin.SoAnnotation()


def _construction(sketch, place, root):
    """Show construction geometry without adding it to the profile or picking."""
    points, counts = [], []
    local = place.inverse().multiply(sketch.Placement)
    for i, geometry in enumerate(sketch.Geometry):
        if not sketch.getConstruction(i):
            continue
        try:
            edge = geometry.toShape()
            if edge.isNull() or not edge.Edges:
                continue
            run = edge.discretize(Deflection=0.05)
            if len(run) >= 2:
                points.extend(tuple(local.multVec(p)) for p in run)
                counts.append(len(run))
        except Exception as exc:
            _fw_log("previewstyle.construction", exc)
    if not counts:
        return
    group = coin.SoSeparator()
    group.setName("SketchConstructionPreview")
    skip = coin.SoPickStyle()
    skip.style = coin.SoPickStyle.UNPICKABLE
    style = coin.SoDrawStyle()
    style.linePattern = 0x18FF
    style.lineWidth = 1
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, len(points), points)
    lines = coin.SoLineSet()
    lines.numVertices.setValues(0, len(counts), counts)
    for node in (skip, style, coords, lines):
        group.addChild(node)
    root.addChild(group)


def _linear_layout(sketch, c):
    """Recover a placed linear dimension in the sketch plane, as in label_for."""
    v = App.Vector
    if c.SecondPos:
        a = sketch.getPoint(c.First, c.FirstPos)
        b = sketch.getPoint(c.Second, c.SecondPos)
    elif c.Second >= 0:
        return None  # e.g. a distance to a curve
    elif c.FirstPos:
        a, b = v(), sketch.getPoint(c.First, c.FirstPos)
    elif c.First >= 0:
        import Part
        g = sketch.Geometry[c.First]
        if not isinstance(g, Part.LineSegment):
            return None
        a, b = g.StartPoint, g.EndPoint
    else:
        return None
    d = b - a
    if c.Type == "DistanceX":
        d = v(d.x, 0, 0)
    elif c.Type == "DistanceY":
        d = v(0, d.y, 0)
    if d.Length < 1e-7 or abs(c.LabelDistance) < 1e-7:
        return None
    y = b + v(-d.y, d.x, 0) * (c.LabelDistance / d.Length)
    x = y - d
    return a, b, x, y


def _angle_layout(geometry, c, scale, flat):
    """Recover the quadrant and radius of a placed two-line Smart Dimension."""
    import math
    import Part
    radius = 2 * c.LabelDistance
    if (radius < 1e-7 or c.First < 0 or c.Second < 0 or
            c.FirstPos not in (1, 2) or c.SecondPos not in (1, 2)):
        return None
    legs = []
    for index, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos)):
        g = geometry[index]
        if not isinstance(g, Part.LineSegment):
            return None
        a, b = g.StartPoint, g.EndPoint
        if pos == 2:
            a, b = b, a
        ray = b - a
        if ray.Length < 1e-7:
            return None
        ray.normalize()
        legs.append((a, b, ray))
    (a, _, u), (b, _, v) = legs
    cross = u.cross(v).z
    angle = math.atan2(cross, u.dot(v))
    if cross < 1e-7 or abs(angle - c.Value) > 1e-5:
        return None
    center = a + u * ((b - a).cross(v).z / cross)
    start = math.atan2(u.y, u.x)

    def direction(t):
        return App.Vector(math.cos(t), math.sin(t), 0)

    steps = max(12, math.ceil(32 * angle))
    arc = [center + direction(start + angle * j / steps) * radius for j in range(steps + 1)]
    runs = [arc]
    size = min(scale, angle * radius * .12)
    for sign, (a, b, ray) in zip((1, -1), legs):
        tip = center + ray * radius
        base = tip + App.Vector(-ray.y, ray.x, 0) * (sign * size)
        w = ray * (.22 * size)
        runs.append((base + w, tip, base - w))
        if (tip - b).dot(ray) > 1e-7:
            runs.append((b, tip))
        elif (tip - a).dot(ray) < -1e-7:
            runs.append((a, tip))
    mid = start + angle * .5
    heading = (math.degrees(mid) % 180) - 90
    # Keep the baseline outside the arc, including when the text is flipped.
    gap = 1 if flat else (.25 if math.sin(mid) >= 0 else 1.25)
    return center + direction(mid) * (radius + scale * gap), heading, runs


def _dimensions(sketch, place, root):
    """Placed dimensions on the sketch plane. Keep existing annotations if enabled."""
    import math
    from . import featuredims
    if featuredims.on(sketch.Document):
        return
    local = place.inverse().multiply(sketch.Placement)
    scale = sketch.Shape.BoundBox.DiagonalLength * 0.018
    group = coin.SoSeparator()
    group.setName("SketchDimensionPreview")
    skip = coin.SoPickStyle()
    skip.style = coin.SoPickStyle.UNPICKABLE
    draw = coin.SoDrawStyle()
    draw.lineWidth = 1
    font = coin.SoFont()
    flat = featuredims.flat_to_screen()
    font.size = 16 if flat else scale
    # A driving dimension keeps its ink even if the sketch is still blue.
    from .style import scene_dark
    appearance = coin.SoGroup()
    appearance.addChild(draw)
    if not scene_dark():
        ink = coin.SoBaseColor()
        ink.rgb = (0.035, 0.035, 0.035)
        appearance.addChild(ink)
    for node in (skip, appearance, font):
        group.addChild(node)
    points, counts = [], []
    geometry = angle_sketch = flags = styles = None
    constraints = sketch.Constraints
    from . import dimdisplay
    for i, c in enumerate(constraints):
        radial = c.Type in ("Radius", "Diameter")
        if (c.Type not in ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle") or
                not c.IsActive or c.InVirtualSpace):
            continue
        try:
            projected = False
            if c.Type == "Diameter" and c.First >= 0:
                import Part
                if geometry is None:
                    geometry = sketch.Geometry
                g = geometry[c.First]
                if flags is None:
                    flags = dimdisplay.display_flags(sketch)
                projected = (isinstance(g, Part.Circle) and
                             ((c.LabelPosition, c.LabelDistance) == (10., 10.)
                              or dimdisplay.display_key(c, i) + dimdisplay.LINEAR in flags))
            if projected:
                if styles is None:
                    styles = dimdisplay.diameter_styles(sketch)
                label, heading, runs = dimdisplay.diameter_layout(g, c, flat, styles)
            elif c.Type == "Angle":
                if geometry is None:
                    geometry = sketch.Geometry
                layout = _angle_layout(geometry, c, scale, flat)
                if layout is None:
                    continue
                label, heading, runs = layout
            else:
                if radial:
                    import Part
                    if c.First < 0:
                        continue
                    if geometry is None:
                        geometry = sketch.Geometry
                    g = geometry[c.First]
                    if not isinstance(g, (Part.Circle, Part.ArcOfCircle)):
                        continue
                    # label_for stores the angle and distance from the near rim.
                    ray = App.Vector(math.cos(c.LabelPosition), math.sin(c.LabelPosition), 0)
                    y = g.Center + ray * g.Radius
                    x = g.Center - ray * g.Radius if c.Type == "Diameter" else g.Center
                    mid = y + ray * c.LabelDistance
                else:
                    layout = _linear_layout(sketch, c)
                    if layout is None:
                        continue
                    a, b, x, y = layout
                axis = y - x
                size = min(scale, axis.Length * 0.12)
                axis.normalize()
                normal = App.Vector(-axis.y, axis.x, 0)
                if not radial:
                    mid = (x + y) * 0.5 + axis * c.LabelPosition
                heading = math.degrees(math.atan2(axis.y, axis.x))
                if heading > 90 or heading <= -90:
                    heading += 180
                    normal = normal * -1
                label = mid + normal * (size if flat else size * .25)
                # Witness lines and two open arrowheads.
                h, w = axis * size, normal * (size * 0.22)
                if radial:
                    end = mid + h * 2 if c.LabelDistance > 0 else y
                    runs = [(x, end), (y-h+w, y, y-h-w)]
                    if c.Type == "Diameter":
                        runs.append((x+h+w, x, x+h-w))
                else:
                    runs = [(a, x, y, b), (x+h+w, x, x+h-w), (y-h+w, y, y-h-w)]
            pos = coin.SoTranslation()
            pos.translation = tuple(local.multVec(label))
            value = coin.SoSeparator()
            value.addChild(pos)
            if c.Type in ("Diameter", "Angle"):
                face = coin.SoFont()
                face.name = "Arial"
                face.size = .105 * g.Radius if projected and not flat else font.size.getValue()
                value.addChild(face)
            if flat:
                text = coin.SoText2()
                text.justification = coin.SoText2.CENTER
            else:
                rot = coin.SoRotation()
                direction = local.Rotation.multiply(App.Rotation(App.Vector(0, 0, 1), heading))
                rot.rotation.setValue(*direction.Q)
                value.addChild(rot)
                text = coin.SoAsciiText()
                text.justification = coin.SoAsciiText.CENTER
            if c.Type == "Angle":
                from . import dimensionpm
                if angle_sketch is None:
                    angle_sketch = dimensionpm._Snapshot(sketch, constraints)
                formatted = " ".join(dimensionpm.text_of(angle_sketch, i).splitlines())
            else:
                formatted = featuredims._styled(sketch.Document, sketch, i, c)
            # Coin's default vector font lacks U+2300.
            text.string.setValue(formatted.replace("⌀", "Ø"))
            value.addChild(text)
            group.addChild(value)
            for run in runs:
                points.extend(tuple(local.multVec(p)) for p in run)
                counts.append(len(run))
        except Exception as exc:
            _fw_log("previewstyle.dimension", exc)
    if points:
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(points), points)
        lines = coin.SoLineSet()
        lines.numVertices.setValues(0, len(counts), counts)
        group.addChild(coords)
        group.addChild(lines)
        root.addChild(group)


def _overlay(sketch, feature):
    """The sketch's profile and construction curves with square end points, drawn over everything (SoAnnotation).

    It hangs under the feature's own node (drawn after its preview, which FreeCAD draws late), so
    it is given in the feature's coordinates."""
    shape = sketch.Shape.copy()
    if shape.isNull() or not shape.Edges:
        return None
    try:
        # A sketch shape already has its placement inside its Body.
        # The parent transform is inherited by the preview node as well.
        if sketch.getParentGeoFeatureGroup() == feature.getParentGeoFeatureGroup():
            place = feature.Placement
        else:
            owner = sketch.getParentGeoFeatureGroup()
            place = feature.getGlobalPlacement()
            if owner is not None:
                place = owner.getGlobalPlacement().inverse().multiply(place)
    except Exception:
        place = feature.Placement
    shape.transformShape(place.inverse().toMatrix())
    root = _late_node()
    root.setName("FreeWorksSketchOnTop")
    style = coin.SoDrawStyle()
    # This overlay can be attached before or after the model's edge sweep.
    # Give it its own DPI-aware width independent of the feature's LineWidth.
    from . import edgescale
    style.setName(edgescale.PROFILE_STROKE)
    style.lineWidth = 2 * edgescale.factor()
    style.pointSize = 7
    colour = coin.SoBaseColor()
    colour.rgb = SKETCH_BLUE
    try:
        from . import sketchconflict, style as theme
        key = "FullyConstrainedColor" if sketch.FullyConstrained else "EditedEdgeColor"
        palette = theme.DARK_SKETCH_COLORS if theme.scene_dark() else theme.SKETCH_COLORS
        colour.rgb = sketchconflict._colour(key, dict(palette)[key])
    except Exception as exc:
        _fw_log("previewstyle.constrained", exc)
    light = coin.SoLightModel()
    light.model = coin.SoLightModel.BASE_COLOR
    depth = coin.SoDepthBuffer()
    depth.test = False      # over the see-through preview, which is drawn late too
    root.addChild(light)
    root.addChild(depth)
    root.addChild(style)
    root.addChild(colour)
    points, counts = [], []
    for edge in shape.Edges:
        run = edge.discretize(Deflection=0.05) if edge.Curve.TypeId != "Part::GeomLine" else [
            edge.Vertexes[0].Point, edge.Vertexes[-1].Point]
        points += [(p.x, p.y, p.z) for p in run]
        counts.append(len(run))
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, len(points), points)
    lines = coin.SoLineSet()
    lines.numVertices.setValues(0, len(counts), counts)
    root.addChild(coords)
    root.addChild(lines)
    try:
        _construction(sketch, place, root)
    except Exception as exc:
        _fw_log("previewstyle.construction profile", exc)
    try:
        _dimensions(sketch, place, root)
    except Exception as exc:
        _fw_log("previewstyle.dimensions", exc)
    corners = [(v.Point.x, v.Point.y, v.Point.z) for v in shape.Vertexes]
    if corners:
        marks = coin.SoSeparator()
        where = coin.SoCoordinate3()
        where.point.setValues(0, len(corners), corners)
        marker = coin.SoMarkerSet()
        marker.markerIndex = coin.SoMarkerSet.SQUARE_LINE_7_7
        marks.addChild(where)
        marks.addChild(marker)
        root.addChild(marks)
    return root


class _SketchOnTop:
    def __init__(self):
        self.shown = {}     # (document, feature name) -> (scene graph, overlay node)

    def slotInEdit(self, view_provider):
        try:
            feature = view_provider.Object
        except Exception:
            return
        if coin is None or feature.TypeId not in SKETCH_FEATURES:
            return
        profile = getattr(feature, "Profile", None)
        sketch = profile[0] if isinstance(profile, tuple) else profile
        if sketch is None or sketch.TypeId != "Sketcher::SketchObject":
            return
        key = (feature.Document.Name, feature.Name)
        # After FreeCAD has opened the panel and drawn the preview
        name = sketch.Name
        def later():
            doc = App.listDocuments().get(key[0])
            if doc is not None and doc.getObject(key[1]) is feature and doc.getObject(name) is sketch:
                self._show(key, name)
        QtCore.QTimer.singleShot(300, later)

    def _show(self, key, sketch_name):
        if key in self.shown:
            return
        doc = App.listDocuments().get(key[0])
        gdoc = Gui.getDocument(key[0]) if doc is not None else None
        sketch = doc.getObject(sketch_name) if doc is not None else None
        try:
            edit = gdoc.getInEdit()
            if sketch is None or edit is None or getattr(editobj.of(edit), "Name", None) != key[1]:
                return
            node = _overlay(sketch, editobj.of(edit))
            if node is None:
                return
            # Inside the feature's own node, after its preview, so it is drawn last
            graph = editobj.of(edit).ViewObject.RootNode
            graph.addChild(node)
            self.shown[key] = (graph, node)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: could not draw the sketch over the preview (%s)\n" % error)

    def slotResetEdit(self, view_provider):
        try:
            feature = view_provider.Object
            key = (feature.Document.Name, feature.Name)
        except Exception:
            return
        entry = self.shown.pop(key, None)
        if entry is not None:
            try:
                entry[0].removeChild(entry[1])
            except Exception as _fw_err:
                _fw_log("previewstyle.py:176", _fw_err)


def show_now(feature, sketch):
    """Let the opening panel draw its sketch ahead of the fallback timer."""
    if (_observer is not None and coin is not None and feature.TypeId in SKETCH_FEATURES
            and sketch.TypeId == "Sketcher::SketchObject"):
        _observer._show((feature.Document.Name, feature.Name), sketch.Name)


def scale_profiles(factor):
    """Update active profile strokes after moving to a different screen."""
    if _observer is not None:
        for graph, node in _observer.shown.values():
            node.getChild(2).lineWidth = 2 * factor


_observer = None


def install():
    """Safe to call more than once."""
    global _observer
    if _observer is None:
        style_parameters()
        _observer = _SketchOnTop()
        Gui.addDocumentObserver(_observer)
