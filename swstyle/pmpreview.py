# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' live preview colours while a feature's PropertyManager is open.

- A boss (Extrude, Revolve, Sweep, Loft, Hole Wizard's boss kinds...): the faces the feature adds
  or changes are drawn in see-through yellow over the part, as SolidWorks' yellow preview.
- A cut (Cut-Extrude, Revolved Cut, Swept Cut, Lofted Cut, Hole): the material the cut takes away
  is drawn back in place as a see-through yellow volume, so the cut reads as SolidWorks' transparent
  preview (the part is seen through it; FreeCAD has already taken the material out).
- Detailed Preview (the eye) has its own drawing and options: this one stands down while it is on.

install(view) is idempotent; propertymanager runs it on every refresh of the panel.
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
from PySide import QtCore, QtWidgets

_PRIMITIVES = ("Box", "Cylinder", "Sphere", "Cone", "Ellipsoid", "Torus", "Prism", "Wedge")
PRIMITIVE_CUTS = {"PartDesign::Subtractive" + name for name in _PRIMITIVES}
PRIMITIVE_BOSSES = {"PartDesign::Additive" + name for name in _PRIMITIVES}
CUTS = PRIMITIVE_CUTS | {"PartDesign::Pocket", "PartDesign::Groove", "PartDesign::SubtractivePipe",
                         "PartDesign::SubtractiveLoft", "PartDesign::SubtractiveHelix", "PartDesign::Hole"}
PATTERNS = {"PartDesign::LinearPattern", "PartDesign::PolarPattern",
            "PartDesign::Mirrored", "PartDesign::MultiTransform"}
BOSSES = PRIMITIVE_BOSSES | PATTERNS | {"PartDesign::Pad", "PartDesign::Revolution", "PartDesign::AdditivePipe",
                             "PartDesign::AdditiveLoft", "PartDesign::AdditiveHelix"}
CUT_TRANSPARENCY = 0.55          # the cut volume: the part shows through it

# look-053b: SOLIDWORKS draws the material a cut removes as a see-through body in the same warm
# yellow as the boss preview, in every viewport theme (0.5.3 drew a Pocket's volume dim olive in
# Light and grey in Dark). Mod/FreeWorks CutPreviewSW = False brings the 0.5.3 look back;
# CutPreviewTransparency (percent) sets how much of the part shows through; the colour itself
# follows Options > Colors > Remove Material, as before. NOT YET CONFIRMED against a SOLIDWORKS read.
CUT_SW_PARAM = "CutPreviewSW"
CUT_ALPHA_PARAM = "CutPreviewTransparency"
CUT_SW_DIFFUSE = (0.70, 0.70, 0.615)     # the boss preview's front (FE-8)
CUT_SW_AMBIENT = (0.20, 0.20, 0.17)
CUT_SW_EMISSIVE = (0.30, 0.29, 0.10)


# previewsw (post-release): what SOLIDWORKS 2024 shows, from its own screenshots
#   shot 50 (Cut-Extrude preview, iso): the part stays UNCUT while the Cut PropertyManager is open; the cut is a flat
#     see-through cap on the face (#bbbea9 on a #a7acc0 top face) and a thin yellow outline of the far end seen
#     through the part. FreeCAD 26.3 showed the finished hole with the volume's lit walls inside it.
#   shot 10d (Boss-Extrude preview): every edge of the preview is a solid light-yellow line; ours were dotted
#     orange (the lines lost the depth test against the preview's own faces).
# Mod/FreeWorks PreviewLookSW (default True; 26.3+) turns all three on; False = 1103s exactly.
PREVIEW_SW_PARAM = "PreviewLookSW"
SW_PREVIEW_EDGE = (0xD6 / 255.0, 0xE1 / 255.0, 0x61 / 255.0)       # shot 10d, line core on white
# the cap over the uncut face, fitted on cloud 26.3 to shot 50's tint relative to its face (+20, +18, -23)
SW_CUT_DIFFUSE = (0x94 / 255.0, 0x96 / 255.0, 0x78 / 255.0)
SW_CUT_EMISSIVE = (0x4A / 255.0, 0x48 / 255.0, 0x0C / 255.0)


def _preview_sw():
    try:
        from . import paths
        return (tuple(map(int, App.Version()[:2])) >= (26, 3)
                and paths.params().GetBool(PREVIEW_SW_PARAM, True))
    except Exception:
        return False


def _cut_sw():
    try:
        from . import paths
        return (tuple(map(int, App.Version()[:2])) >= (26, 3)
                and paths.params().GetBool(CUT_SW_PARAM, True))
    except Exception:
        return False


# look-053d: SOLIDWORKS previews every cut the same way (Cut-Extrude, Hole Wizard, Revolved Cut, Swept
# and Lofted Cut, cut primitives): the see-through yellow volume of the removed material, with the
# part's result behind it. 053b/c gave that look to the Pocket only; the others kept the 0.5.3 overlay
# on top of FreeCAD's own red tool preview. Mod/FreeWorks CutPreviewSWAllCuts = False keeps the
# Pocket-only look (only read while CutPreviewSW is on).
CUT_ALL_PARAM = "CutPreviewSWAllCuts"


def _cut_all():
    try:
        from . import paths
        return _cut_sw() and paths.params().GetBool(CUT_ALL_PARAM, True)
    except Exception:
        return False


def _sw_cut_look(feature):
    """True when this cut feature is drawn with the SOLIDWORKS cut look (or the Pocket's 0.5.3 look)."""
    type_id = getattr(feature, "TypeId", "")
    if type_id == "PartDesign::Pocket":
        return True
    return type_id in CUTS and _cut_all()


# look-053c: the SOLIDWORKS cut look's colours as settings, so the numbers read from SOLIDWORKS drop in
# without a new build. Mod/FreeWorks strings "RRGGBB" (hex, '#' optional); empty or bad = the default.
CUT_COLOUR_PARAMS = (("CutPreviewDiffuse", "diffuse"), ("CutPreviewAmbient", "ambient"),
                     ("CutPreviewEmissive", "emissive"), ("CutPreviewEdge", "edge"))


def _hex(text):
    import re
    text = (text or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", text):      # r2: "-1-1-1", " 1 2 3", "+F+F+F" fall back too
        return None
    return tuple(int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def cut_colours():
    """diffuse, ambient, emissive (RGB 0..1) and edge (RGB or None = the overlay's own) of the
    SOLIDWORKS cut look."""
    out = {"diffuse": CUT_SW_DIFFUSE, "ambient": CUT_SW_AMBIENT, "emissive": CUT_SW_EMISSIVE, "edge": None}
    if _preview_sw():       # previewsw: the cap over the uncut part (shot 50); settings still win
        out["diffuse"], out["emissive"] = SW_CUT_DIFFUSE, SW_CUT_EMISSIVE
    try:
        from . import paths
        p = paths.params()
        for name, key in CUT_COLOUR_PARAMS:
            rgb = _hex(p.GetString(name, ""))
            if rgb is not None:
                out[key] = rgb
    except Exception:
        pass
    return out


def cut_transparency():
    """0..0.9: how see-through the cut volume is (CutPreviewTransparency, default 55 %)."""
    try:
        from . import paths
        value = paths.params().GetInt(CUT_ALPHA_PARAM, int(round(CUT_TRANSPARENCY * 100)))
        return max(0.0, min(0.9, value / 100.0))
    except Exception:
        return CUT_TRANSPARENCY


def _alive(w):
    try:
        w.objectName()
        return True
    except RuntimeError:
        return False


def _edited():
    try:
        edit = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
        return editobj.of(edit) if edit is not None else None
    except Exception:
        return None


def kind_of(feature):
    """"cut", "boss" or None for the feature under edit."""
    if feature is None:
        return None
    t = feature.TypeId
    if t in CUTS:
        return "cut"
    if t in PATTERNS and getattr(feature, "TransformMode", "Features") == "Features":
        # A whole-shape copy adds stock even when its last feature is a cut.
        originals = getattr(feature, "Originals", ())
        if originals and all(getattr(o, "TypeId", "") in CUTS for o in originals):
            return "cut"
    if t in BOSSES:
        return "boss"
    if t == "PartDesign::FeaturePython" or t.endswith("FeaturePython"):
        kind = (getattr(feature, "SWStyleKind", "") or "")
        return "cut" if "Cut" in kind else ("boss" if kind else None)
    return None


def _sw_scene():
    """look-053: the Light scene on the 26.3 renderer, the scene the warm SOLIDWORKS preview colours
    below were matched in (our FE-8 Boss-Extrude shot). They were written for 0.5.3's model-pinned
    lights; style.SW_VIEW_LIGHTS (lights following the view) gives the same Trimetric face colours,
    so the preview keeps them whether or not the lights are pinned (only the boss front's diffuse
    differs, see _pad_layers). It no longer follows Edit Scene's Lock environment (realview.locked):
    the lights follow the camera unless LightsLockedToModel is on."""
    try:
        from . import style
        return (tuple(map(int, App.Version()[:2])) >= (26, 3) and not style.scene_dark()
                and style.current_scene() in (-1, 0))
    except Exception:
        return False


def _separate_tools(tool):
    """A flat compound of cutters whose exact boxes have space between them."""
    if tool.ShapeType != "Compound":
        return False
    parts = tool.childShapes()
    if not 1 <= len(parts) <= 256:
        return False
    bounds = []
    for part in parts:
        if part.ShapeType != "Solid":
            return False
        b = part.optimalBoundingBox(False)
        if not b.isValid():
            return False
        bounds.append((b.XMin, b.XMax, b.YMin, b.YMax, b.ZMin, b.ZMax))
    active = []
    eps = 1e-6
    for x, xx, y, yy, z, zz in sorted(bounds):
        active = [other for other in active if other[0] + eps >= x]
        for _, low, high, bottom, top in active:
            if (high + eps >= y and yy + eps >= low
                    and top + eps >= z and zz + eps >= bottom):
                return False
        active.append((xx, y, yy, z, zz))
    return True


def _block_bounds(stock):
    """Exact bounds for a plain axis-aligned solid box.
    Geometry is in body coordinates. Use exact bounds, independent of meshing."""
    try:
        if (stock.countElement("Face") != 6
                or stock.countElement("Solid") != 1):
            return None
        import Part
        block = stock.Solids[0]
        if (block.countElement("Face") != 6 or block.countElement("Wire") != 6
                or block.countElement("Edge") != 12 or block.countElement("Vertex") != 8):
            return None
        sides = set()
        for face in block.Faces:
            if not isinstance(face.Surface, Part.Plane):
                return None
            normal = face.normalAt(0, 0)
            axis = max(range(3), key=lambda i: abs(normal[i]))
            if any(abs(normal[i]) > 1e-12 for i in range(3) if i != axis):
                return None
            sides.add((axis, normal[axis] > 0))
        if len(sides) != 6:
            return None
        return block.optimalBoundingBox(False)
    except Exception:
        return None


def _in_block(stock, tool, outer=None):
    try:
        if tool.ShapeType not in ("Solid", "Compound"):
            return False
        if outer is None:
            outer = _block_bounds(stock)
        if outer is None:
            return False
        inner = tool.optimalBoundingBox(False)
        # Allow roundoff from converting the sketch frame to body coordinates.
        fits = all(gap >= -1e-9 for gap in (
            inner.XMin - outer.XMin, inner.YMin - outer.YMin, inner.ZMin - outer.ZMin,
            outer.XMax - inner.XMax, outer.YMax - inner.YMax, outer.ZMax - inner.ZMax))
        return fits and (tool.ShapeType == "Solid" or _separate_tools(tool))
    except Exception:
        return False


def _clip_bores(outer, tool):
    """Clip separate vertical cylinders to the two horizontal stock faces.
    Other profiles and partial side intersections use the exact Boolean."""
    import Part
    try:
        if tool.ShapeType != "Compound" or tool.countElement("Solid") < 8 or not _separate_tools(tool):
            return None
        bores = []
        for solid in tool.childShapes():
            if (solid.countElement("Face") != 3 or solid.countElement("Wire") != 3
                    or solid.countElement("Edge") != 3 or solid.countElement("Vertex") != 2
                    or solid.Orientation != "Forward"):
                return None
            wall = None
            for face in solid.Faces:
                surface = face.Surface
                if not isinstance(surface, (Part.Plane, Part.Cylinder)):
                    return None
                axis = surface.Axis
                if abs(axis.x) > 1e-12 or abs(axis.y) > 1e-12:
                    return None
                if isinstance(surface, Part.Cylinder):
                    if wall is not None or face.Orientation != "Forward":
                        return None
                    wall = surface
            if wall is None:
                return None
            r, center = wall.Radius, wall.Center
            if (center.x - r <= outer.XMin or center.x + r >= outer.XMax
                    or center.y - r <= outer.YMin or center.y + r >= outer.YMax):
                return None
            bounds = solid.optimalBoundingBox(False)
            low = max(bounds.ZMin, outer.ZMin)
            height = min(bounds.ZMax, outer.ZMax) - low
            if height <= 1e-6:
                return None
            bores.append((r, height, App.Vector(center.x, center.y, low)))
        return Part.makeCompound([Part.makeCylinder(*args) for args in bores])
    except Exception:
        return None


def _clip_holes(stock, outer, tool):
    """Intersect one translated hole with a uniform slab at constant depth."""
    import Part
    try:
        if tool.countElement("Solid") < 8 or not _separate_tools(tool):
            return None
        parts = tool.childShapes()
        first = parts[0]
        frame = first.Placement
        bounds = first.optimalBoundingBox(False)
        offsets = []
        for part in parts:
            place = part.Placement
            delta = place.Base - frame.Base
            if (not first.isPartner(part) or first.Orientation != part.Orientation
                    or not frame.Rotation.isSame(place.Rotation, 1e-12)
                    or delta.z != 0
                    or bounds.XMin + delta.x <= outer.XMin + 1e-6
                    or bounds.XMax + delta.x >= outer.XMax - 1e-6
                    or bounds.YMin + delta.y <= outer.YMin + 1e-6
                    or bounds.YMax + delta.y >= outer.YMax - 1e-6):
                return None
            offsets.append(delta)
        clipped = first.common(stock)
        if clipped.countElement("Solid") != 1:
            return None
        return Part.makeCompound([clipped.translated(d) for d in offsets])
    except Exception:
        return None


def removed(feature):
    """The material a cut takes away: its base less its result."""
    base = getattr(feature, "BaseFeature", None)
    if base is None or base.Shape.isNull() or feature.Shape.isNull():
        return []
    try:
        # the cut's own tool against the base (the same material, 10-40x faster than base less result:
        # 0.11 s against 4.6 s on the Alloy Wheel)
        tool = getattr(feature, "AddSubShape", None)
        if tool is not None and not tool.isNull() and tool.countElement("Solid"):
            # Pocket and primitive tools are local to the feature. Intersect
            # them with the stock in body coordinates before placing the preview.
            if feature.TypeId == "PartDesign::Pocket" or feature.TypeId in PRIMITIVE_CUTS:
                tool = tool.copy()
                tool.transformShape(feature.Placement.toMatrix())
            stock = base.Shape
            # A fully contained Pocket removes exactly its tool. Keep the
            # Boolean intersection for side crossings and uncertain cuts.
            outer = _block_bounds(stock) if feature.TypeId in ("PartDesign::Pocket", "PartDesign::Hole") else None
            gone = None
            if outer is not None:
                if _in_block(stock, tool, outer):
                    gone = tool
                elif feature.TypeId == "PartDesign::Pocket":
                    gone = _clip_bores(outer, tool)
                else:
                    gone = _clip_holes(stock, outer, tool)
            if gone is None:
                gone = tool.common(stock)
            if gone.countElement("Solid"):
                return [f for f in gone.Faces if f.Area > 1e-6]
        gone = base.Shape.cut(feature.Shape)
        return [f for f in gone.Faces if f.Area > 1e-6]
    except Exception:
        return []


def added(feature):
    """The faces a boss adds (the faces of the base it only trims stay as they are)."""
    from . import filletpm
    base = getattr(feature, "BaseFeature", None)
    try:
        if base is None or base.Shape.isNull():
            return list(feature.Shape.Faces)
        return filletpm.new_faces(base.Shape, feature.Shape)
    except Exception:
        return []


def _pocket_parent(feature):
    # Overlay uses the view scene root. Apply only the placement above
    # the feature, since added() and removed() supply body-space faces.
    group = feature.getParentGeoFeatureGroup()
    result = App.Placement()
    while group is not None:
        result = group.Placement.multiply(result)
        group = group.getParentGeoFeatureGroup()
    return result


def _eye_on(view):
    for box in view.findChildren(QtWidgets.QWidget, "SWStyle_DetailedPreview"):
        try:
            if box.on:
                return True
        except RuntimeError as _fw_err:
            _fw_log("pmpreview.py:110", _fw_err)
    return False


def _fine_cylinder(points, triangles, surface):
    """Check radial chord error on each wall facet, independent of placement."""
    axis = surface.Axis
    radius = surface.Radius
    # Require at least the angular resolution of a 48-sided circle and at
    # most 0.05 mm sagitta, even at coarse user display settings.
    import math
    error = min(0.05, radius * (1 - math.cos(math.pi / 48)))
    limit = 4 * error * (2 * radius - error) + 1e-12
    # Work in the radial plane. Project each point once rather than
    # allocating three FreeCAD vectors per triangle for its edges.
    if axis.x == axis.y == 0:
        projected = [(p.x, p.y) for p in points]
    elif axis.y == axis.z == 0:
        projected = [(p.y, p.z) for p in points]
    elif axis.x == axis.z == 0:
        projected = [(p.x, p.z) for p in points]
    else:
        ref = App.Vector(1, 0, 0) if abs(axis.x) < 0.8 else App.Vector(0, 1, 0)
        u = axis.cross(ref).normalize()
        v = axis.cross(u)
        projected = [(p.dot(u), p.dot(v)) for p in points]
    for a, b, c in triangles:
        x1, y1 = projected[a]
        x2, y2 = projected[b]
        x3, y3 = projected[c]
        dx, dy = x1 - x2, y1 - y2
        if dx*dx + dy*dy > limit:
            return False
        dx, dy = x2 - x3, y2 - y3
        if dx*dx + dy*dy > limit:
            return False
        dx, dy = x3 - x1, y3 - y1
        if dx*dx + dy*dy > limit:
            return False
    return True


def _pad_mesh(feature, faces):
    """Read FreeCAD's current display triangles for a straight first pad.
    Use one mesh source for the entire overlay so shared edges match.
    """
    if (feature.TypeId != "PartDesign::Pad" or feature.BaseFeature is not None
            or tuple(map(int, App.Version()[:2])) < (26, 3)):
        return None
    import Part
    try:
        axis = feature.Direction
        if abs(axis.Length - 1) > 1e-5:
            return None
        surfaces = [face.Surface for face in faces]
        if not any(isinstance(s, Part.Cylinder) for s in surfaces):
            return None
        mesh = []
        for face, surface in zip(faces, surfaces):
            curve = isinstance(surface, Part.Cylinder)
            if curve:
                if abs(surface.Axis.dot(axis)) < 1 - 1e-6:
                    return None
            elif not isinstance(surface, Part.Plane):
                return None
            points, triangles = face.getFacesFromSubElement("Face", 1)
            if not triangles or not points:
                return None
            if curve and not _fine_cylinder(points, triangles, surface):
                return None
            mesh.append((points, triangles))
        return mesh
    except (AttributeError, RuntimeError, IndexError, TypeError, ValueError, Part.OCCError):
        return None


def _bore_offsets(faces):
    """Recognize identical translated vertical walls with matching full disk caps."""
    import Part
    import math
    if not faces or len(faces) % 3:
        return None
    # Boolean removal of a pattern often orders the top cap before the
    # wall. Require one consistent face order for every translated mesh.
    cap_first = isinstance(faces[0].Surface, Part.Plane)
    offsets = []
    for i in range(0, len(faces), 3):
        wall, top, bottom = faces[i:i+3]
        if cap_first:
            wall, top = top, wall
        surface = wall.Surface
        if (not isinstance(surface, Part.Cylinder) or wall.Orientation != "Forward"
                or abs(surface.Axis.z - 1) > 1e-12 or wall.countElement("Edge") != 3):
            return None
        u, v, low, high = wall.ParameterRange
        if abs(v - u - 2 * math.pi) > 1e-10 or high <= low:
            return None
        center = surface.Center
        edges = wall.Edges
        for cap, sign, z in ((top, 1, high), (bottom, -1, low)):
            if (not isinstance(cap.Surface, Part.Plane) or cap.countElement("Edge") != 1
                    or abs(cap.normalAt(0, 0).z - sign) > 1e-12):
                return None
            edge = cap.Edges[0]
            if not any(edge.isSame(boundary) for boundary in edges):
                return None
            circle = edge.Curve
            if (not isinstance(circle, Part.Circle) or not edge.isClosed()
                    or abs(circle.Radius - surface.Radius) > 1e-9
                    or (circle.Center - center - App.Vector(0, 0, z)).Length > 1e-8):
                return None
        if not offsets:
            origin, radius, height = center + App.Vector(0, 0, low), surface.Radius, high - low
        elif abs(surface.Radius - radius) > 1e-9 or abs(high - low - height) > 1e-9:
            return None
        offsets.append(center + App.Vector(0, 0, low) - origin)
    return offsets


def _pocket_outline(faces, *, require_seam=False):
    # Cap and wall share the same rim. The closing seam of a periodic
    # face is not a physical edge and draws a line through the stock.
    import Part
    if require_seam and all(isinstance(f.Surface, Part.Plane) for f in faces):
        return None
    seen = {}
    outline = []
    seam = False
    for face in faces:
        for edge in face.Edges:
            try:
                if edge.Degenerated or edge.isSeam(face):
                    seam = True
                    continue
                bucket = seen.setdefault(edge.hashCode(), [])
                if any(edge.isSame(other) for other in bucket):
                    continue
                bucket.append(edge)
            except (AttributeError, RuntimeError, TypeError, ValueError, Part.OCCError):
                pass
            outline.append(edge)
    # Keep the calibrated line opacity on ordinary planar boss previews.
    return outline if seam or not require_seam else None


def _hole_copies(faces):
    # A native hole array normally references the same topology at each
    # sketch point. Reuse a complete group only for pure translations.
    first = faces[0]
    count = next((i for i in range(1, min(17, len(faces))) if first.isPartner(faces[i])), 0)
    if not count or len(faces) % count or len(faces) < 8 * count:
        return None
    group = faces[:count]
    frames = [f.Placement for f in group]
    offsets = []
    for start in range(0, len(faces), count):
        delta = faces[start].Placement.Base - frames[0].Base
        for j, base in enumerate(group):
            face = faces[start + j]
            frame = face.Placement
            if (not base.isPartner(face) or base.Orientation != face.Orientation
                    or not frame.Rotation.isSame(frames[j].Rotation, 1e-12)
                    or (frame.Base - frames[j].Base - delta).Length > 1e-9):
                return None
        offsets.append(delta)
    return offsets


def _pocket_mesh(feature, faces):
    """Mesh many round bores together without changing the document's display mesh."""
    if ((feature.TypeId not in ("PartDesign::Pocket", "PartDesign::Hole") and feature.TypeId not in PATTERNS)
            or len(faces) < 24
            or tuple(map(int, App.Version()[:2])) < (26, 3)):
        return None
    import Part
    try:
        # Use the same deflection as the per-face fallback. OCC can reuse
        # the common edge samples and distribute this single meshing job.
        walls = 0
        for face in faces:
            if isinstance(face.Surface, Part.Cylinder):
                walls += 1
            elif feature.TypeId == "PartDesign::Hole" and isinstance(face.Surface, Part.Cone):
                continue
            elif not isinstance(face.Surface, Part.Plane):
                return None
        if walls < 8:
            return None
        # Tessellate one complete bore once, then translate all three
        # faces together. Keep the original batch path for mixed profiles.
        offsets = _hole_copies(faces) if feature.TypeId == "PartDesign::Hole" else None
        if offsets is None:
            offsets = _bore_offsets(faces)
        count = len(faces) // len(offsets) if offsets else len(faces)
        batch = Part.makeCompound(faces[:count]).copy()
        batch.tessellate(0.05)
        mesh = [face.getFacesFromSubElement("Face", 1) for face in batch.childShapes()]
        if offsets and len(mesh) == count and all(p and t for p, t in mesh):
            return [([p + delta for p in points], triangles)
                    for delta in offsets for points, triangles in mesh]
        if len(mesh) == len(faces) and all(p and t for p, t in mesh):
            return mesh
    except (AttributeError, RuntimeError, IndexError, TypeError, ValueError, Part.OCCError):
        pass
    return None


def _pad_layers(feature, faces):
    """Separate the caps of a straight first pad from its translucent walls."""
    try:
        from . import style
        if (feature.TypeId != "PartDesign::Pad" or feature.BaseFeature is not None
                or tuple(map(int, App.Version()[:2])) < (26, 3) or style.scene_dark()):
            return faces, None
        import Part
        from pivy import coin
        axis = feature.Direction
        if abs(axis.Length - 1) > 1e-5:
            return faces, None
        caps, walls = [], []
        for face in faces:
            surface = face.Surface
            if isinstance(surface, Part.Cylinder) and abs(surface.Axis.dot(axis)) > 1 - 1e-6:
                # A straight extruded arc has a constant axis but changing normals.
                walls.append(face)
                continue
            if not isinstance(surface, Part.Plane):
                return faces, None
            parallel = abs(face.normalAt(0, 0).dot(axis))
            if parallel > 1 - 1e-6:
                caps.append(face)
            elif parallel < 1e-6:
                walls.append(face)
            else:
                return faces, None
        if len(caps) != 2 or not walls:
            return faces, None
        front = coin.SoMaterial()
        front.diffuseColor = (0.53, 0.53, 0.477)
        front.emissiveColor = (0.08, 0.08, 0.08)
        front.transparency = 0.4
        back = coin.SoMaterial()
        back.diffuseColor = (0.22, 0.22, 0.198)
        back.emissiveColor = (0.89, 0.89, 0.59)
        back.transparency = 0.12
        if (len(walls) == 4 and _sw_scene()
                and all(isinstance(w.Surface, Part.Plane) for w in walls)):
            # Restrict additive back lighting to a straight rectangular boss.
            # A concave profile could show more than one rear wall in a pixel.
            axis0 = walls[0].normalAt(0, 0)
            if all(
                    abs(axis0.dot(w.normalAt(0, 0))) < 1e-6
                    or abs(axis0.dot(w.normalAt(0, 0))) > 1 - 1e-6 for w in walls[1:]):
                front.ambientColor = back.ambientColor = (0., 0., 0.)
                # look-053: 0.99 is for the model-pinned lights (LightsLockedToModel); under
                # SW_VIEW_LIGHTS 0.70 gives FE-8 (top #b2b29b)
                try:
                    from . import style as _style
                    pinned = _style.model_lights()
                except Exception:
                    pinned = False
                front.diffuseColor = (0.99, 0.99, 0.87) if pinned else (0.70, 0.70, 0.615)
                front.emissiveColor = (0.24, 0.24, 0.18)
                front.transparency = 0.11
                back.diffuseColor = (0., 0., 0.)
                back.emissiveColor = (0.90, 0.89, 0.32)
                back.transparency = 0.68
                # The rear faces are already in their own separator. Apply
                # additive blending only there, keeping the outline unchanged.
                rear = coin.SoGroup()
                blend = coin.SoTransparencyType()
                blend.value = coin.SoTransparencyType.DELAYED_ADD
                rear.addChild(blend)
                rear.addChild(back)
                return caps + walls, (len(caps), front, rear, (0.195, 0.18, 0.17))
        if len(walls) == 1 and isinstance(walls[0].Surface, Part.Cylinder) and _sw_scene():
            # With the default scene's soft ambient light, let the
            # near wall catch the key and keep the far wall warm
            # through the translucent cap.
            front.ambientColor = back.ambientColor = (0., 0., 0.)
            front.diffuseColor = (0.40, 0.40, 0.36)
            front.emissiveColor = (0.395, 0.395, 0.315)
            front.transparency = 0.25
            back.diffuseColor = (0.035, 0.035, 0.0315)
            back.emissiveColor = (0.87, 0.87, 0.64)
            back.transparency = 0.085
        return caps + walls, (len(caps), front, back)
    except Exception as exc:
        _fw_log("pmpreview.pad_layers", exc)
        return faces, None


class Preview(QtCore.QObject):
    """One task view's live preview, polled."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self._failed_key = None
        self.overlay = None
        self.key = None
        self.kind = None
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(250)
        view.destroyed.connect(self.stop)

    def poll(self):
        if not _alive(self.view) or not self.view.isVisible():
            self.clear()
            return
        from . import calmrecompute
        if calmrecompute.rebuilding():
            return          # the removed material is a shape operation: at the next poll
        feature = _edited()
        kind = kind_of(feature)
        if kind is None or _eye_on(self.view):
            self.clear()
            return
        if kind == "cut" and getattr(self, "_native_boxes", None):
            self._keep_native_off(feature)
        if kind == "cut":
            self._show_uncut()
        if feature.TypeId in ("PartDesign::Revolution", "PartDesign::Groove"):
            from . import revolvepm
            # FreeCAD can compute a temporary volume around V_Axis
            # while the axis field is empty. Do not draw that volume.
            if (revolvepm.waiting_for_axis(feature) or revolvepm.missing_end(feature)
                    or revolvepm.excessive_sweep(feature) or not feature.isValid()):
                self.clear()
                return
        try:
            trim = (revolvepm.parallel_trim(feature) if feature.TypeId == "PartDesign::Revolution"
                    and getattr(feature, "SWParallelOffset", False) else None)
            shape = trim.Shape if trim is not None else feature.Shape
            local_mesh = (feature.TypeId in ("PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Hole")
                          or feature.TypeId in PRIMITIVE_CUTS or feature.TypeId in PRIMITIVE_BOSSES
                          or feature.TypeId in PATTERNS)
            parent = (_pocket_parent(feature) if local_mesh or feature.TypeId in
                      ("PartDesign::Revolution", "PartDesign::Groove") else None)
            rgb = self._preferred_colour(kind)
            # Default Pad layers and Pocket emission follow the viewport scene
            # even when editing leaves the shape and its placement unchanged.
            scene = None
            if rgb is None and (feature.TypeId in ("PartDesign::Pad", "PartDesign::Pocket")
                                or (kind == "cut" and _sw_cut_look(feature))):
                try:
                    from . import style, realview
                    warm = _sw_scene()
                    scene = (warm, feature.TypeId == "PartDesign::Pad" and style.scene_dark(),
                             _cut_sw() and (cut_transparency(),
                                            tuple(sorted(cut_colours().items()))),    # look-053b/c: a live switch redraws
                             _preview_sw())
                except Exception:
                    pass
            key = (feature.Name, kind, rgb, scene, shape.hashCode(), shape.countElement("Face"),
                   id(Gui.ActiveDocument.ActiveView),
                   (tuple(parent.Base), tuple(parent.Rotation.Q)) if parent is not None else None)
        except Exception:
            self.clear()
            return
        if key == self.key:
            return
        retry = key == self._failed_key
        self.clear()
        self.key = key
        faces = (list(shape.Faces) if trim is not None else
                 removed(feature) if kind == "cut" else added(feature))
        if not faces:
            return
        try:
            from . import filletpm
            move = parent is not None and not parent.isIdentity()
            if move and not local_mesh:
                faces = [face.transformed(parent.toMatrix()) for face in faces]
            self.overlay = filletpm.Overlay()
            layers = None
            if kind == "boss" and rgb is None:
                faces, layers = _pad_layers(feature, faces)
            mesh = _pad_mesh(feature, faces) if kind == "boss" else _pocket_mesh(feature, faces)
            options = {}
            if (feature.TypeId in ("PartDesign::Pocket", "PartDesign::Hole")
                    or feature.TypeId in PRIMITIVE_CUTS or feature.TypeId in PRIMITIVE_BOSSES):
                options["outline"] = _pocket_outline(faces)
            elif feature.TypeId == "PartDesign::Pad" or feature.TypeId in PATTERNS:
                outline = _pocket_outline(faces, require_seam=True)
                if outline is not None:
                    options["outline"] = outline
            self.overlay.show_preview(faces, sections=False, wall_layers=layers, mesh=mesh, **options)
            if move and local_mesh:
                # Keep shared edges, body-space directions and the display
                # mesh together. Place faces and their outline once at scene root.
                from pivy import coin
                xf = coin.SoTransform()
                xf.translation.setValue(*parent.Base)
                xf.rotation.setValue(coin.SbRotation(*parent.Rotation.Q))
                self.overlay.preview.insertChild(xf, 0)
            if kind == "cut":
                if feature.TypeId != "PartDesign::Pocket" and _cut_all():
                    self._native_result(feature)
                self._see_through()
                if (feature.TypeId in PRIMITIVE_CUTS
                        or feature.TypeId in ("PartDesign::Pocket", "PartDesign::Hole")):
                    # Stock and cut can share a floor. Keep the fill just
                    # ahead of it while retaining occlusion by nearer stock.
                    from pivy import coin
                    bias = coin.SoPolygonOffset()
                    bias.factor = -0.1
                    bias.units = -2.0
                    bias.styles = coin.SoPolygonOffset.FILLED
                    self.overlay.preview.insertChild(bias, 1 if move else 0)
            self._colour(kind, rgb, layers[3] if layers and len(layers) > 3 else None)
            self.kind = kind
        except Exception as error:
            App.Console.PrintLog("FreeCAD: preview: %s\n" % error)
            # A partially attached overlay must be detached. Retry once
            # on the next poll without spinning on a permanent renderer error.
            self.clear()
            if retry:
                self.key = key
            else:
                self._failed_key = key

    def _show_uncut(self):
        """previewsw: SOLIDWORKS keeps the part uncut while a cut's PropertyManager is open (shot 50): FreeCAD's own
        "Show final result" (a hidden box on the page) is turned off once per page. It is not a saved setting; FreeCAD
        shows the finished feature again when the page closes."""
        if not _preview_sw():
            return
        done = getattr(self, "_uncut_box", None)
        if done is not None and _alive(done):
            return          # already done for this page (the poll runs every 250 ms: no search each time)
        try:
            for box in self.view.findChildren(QtWidgets.QCheckBox, "showFinalCheckBox"):
                self._uncut_box = box
                if box.property("fw_sw_uncut"):
                    continue
                box.setProperty("fw_sw_uncut", True)
                if box.isChecked():
                    box.setChecked(False)
        except RuntimeError as _fw_err:
            _fw_log("pmpreview.py:uncut", _fw_err)

    def _sw_edges(self, offset_faces):
        """previewsw: the preview's edges as solid light-yellow lines (shot 10d). offset_faces pushes the faces back
        a little so the lines on their borders are no longer cut into dashes."""
        if not _preview_sw():
            return
        from pivy import coin
        for node in self._style_nodes():
            if (isinstance(node, coin.SoSeparator) and node.getNumChildren()
                    and isinstance(node.getChild(0), coin.SoBaseColor)):
                node.getChild(0).rgb.setValue(*SW_PREVIEW_EDGE)
                for i in range(node.getNumChildren()):
                    style = node.getChild(i)
                    if isinstance(style, coin.SoDrawStyle) and style.lineWidth.getValue() < 2.0:
                        # A 1 px line on the part's own border loses every other pixel to the
                        # part's faces; 2 px keeps the edge whole, like shot 10d.
                        style.lineWidth = 2.0
                if not (node.getNumChildren() > 1 and isinstance(node.getChild(1), coin.SoDepthBuffer)):
                    try:
                        # Pull the lines a hair toward the camera so the part's own edge lines, at the
                        # same depth, can't cut them into dashes.
                        front = coin.SoDepthBuffer()
                        front.range.setValue(0.0, 0.9995)
                        node.insertChild(front, 1)    # after the colour, which others look for at 0
                    except Exception:
                        pass
        if offset_faces:
            sep = self.overlay.preview
            if sep.getNumChildren() and isinstance(sep.getChild(0), coin.SoPolygonOffset):
                return
            bias = coin.SoPolygonOffset()
            bias.factor = 1.0
            bias.units = 1.0
            bias.styles = coin.SoPolygonOffset.FILLED
            sep.insertChild(bias, 0)

    def _preferred_colour(self, kind):
        """optioncolors-1119: Options > Colors > Add Material (a boss) or Remove Material (a cut), else
        Temporary Graphics Shaded, else SolidWorks' yellow."""
        try:
            from . import optionspages
            rgb = optionspages.kept_color("Add Material" if kind == "boss" else "Remove Material")
            rgb = rgb or optionspages.kept_color("Temporary Graphics Shaded")
        except Exception:
            rgb = None
        return rgb

    def _style_nodes(self):
        nodes = getattr(self.overlay, "_preview_style_nodes", None)
        if nodes is not None:
            return nodes
        sep = self.overlay.preview
        return (sep.getChild(i) for i in range(sep.getNumChildren()))

    def _colour(self, kind, rgb, cap_emission=None):
        if (rgb is None and kind == "boss" and tuple(map(int, App.Version()[:2])) >= (26, 3)
                and getattr(_edited(), "TypeId", "") == "PartDesign::Revolution"):
            # Keep the shadowed side warm even when the profile is facing away
            # from the key light. A user-specified material colour takes priority.
            from pivy import coin
            for node in self._style_nodes():
                if isinstance(node, coin.SoMaterial):
                    node.ambientColor.setValue(0.05, 0.05, 0.04)
                    node.diffuseColor.setValue(0.20, 0.20, 0.18)
                    node.emissiveColor.setValue(0.92, 0.90, 0.53)
                    node.transparency = 0.23
                    break
            self._sw_edges(offset_faces=True)    # previewsw r2: Revolve edges as the Extrude's (shot 10d)
            return None
        # Pad already has a native tinted preview behind this layer. The
        # fillet overlay's yellow emission would otherwise tint it twice.
        if (rgb is None and kind == "cut" and tuple(map(int, App.Version()[:2])) >= (26, 3)
                and _sw_cut_look(_edited())):
            from pivy import coin
            from . import style, realview
            warm = _sw_scene()
            sw = _cut_sw()
            look = cut_colours() if sw else None
            for node in self._style_nodes():
                if isinstance(node, coin.SoMaterial) and sw:
                    node.diffuseColor.setValue(*look["diffuse"])
                    node.ambientColor.setValue(*look["ambient"])
                    node.emissiveColor.setValue(*look["emissive"])
                    node.transparency = cut_transparency()
                elif isinstance(node, coin.SoMaterial):
                    node.diffuseColor.setValue(0.30, 0.30, 0.29)
                    if warm:
                        # Compensate for the cool ambient light on the cut floor.
                        node.ambientColor.setValue(0.20, 0.20, 0.17)
                        node.emissiveColor.setValue(0.143, 0.143, 0.0)
                    else:
                        node.emissiveColor.setValue(0.05, 0.05, 0.05)
                    node.transparency = 0.62
                elif ((warm or sw) and isinstance(node, coin.SoSeparator) and node.getNumChildren()
                      and isinstance(node.getChild(0), coin.SoBaseColor)):
                    # Show the end outline through the stock. Keep depth testing
                    # on the volume and isolate the line state in its separator.
                    if sw and look["edge"] is not None:
                        node.getChild(0).rgb.setValue(*look["edge"])    # look-053c CutPreviewEdge
                    elif sw and _preview_sw():
                        node.getChild(0).rgb.setValue(*SW_PREVIEW_EDGE)    # previewsw: shot 50's far-end outline
                    depth = coin.SoDepthBuffer()
                    depth.test = False
                    depth.write = False
                    light = coin.SoLightModel()
                    light.model = coin.SoLightModel.BASE_COLOR
                    node.insertChild(depth, 0)
                    node.insertChild(light, 1)
            return None
        if (rgb is None and kind == "boss" and tuple(map(int, App.Version()[:2])) >= (26, 3)
                and getattr(_edited(), "TypeId", "") == "PartDesign::Pad"):
            from pivy import coin
            for node in self._style_nodes():
                if isinstance(node, coin.SoMaterial):
                    node.diffuseColor.setValue(0.4, 0.4, 0.38)
                    node.emissiveColor.setValue(*(cap_emission or (0.15, 0.15, 0.15)))
                    node.transparency = 0.4
                    break  # Only the cap material. Separate wall materials are ready.
            self._sw_edges(offset_faces=True)
            return None
        if rgb is None:
            if kind == "boss":
                self._sw_edges(offset_faces=True)    # previewsw r2: every other boss preview (loft, sweep, primitives...)
            return None
        from pivy import coin
        for node in self._style_nodes():
            if isinstance(node, coin.SoMaterial):
                # The default overlay emits warm yellow. Tint all lighting
                # terms with the chosen hue, including a true black override.
                node.diffuseColor.setValue(*rgb)
                node.ambientColor.setValue(*(0.2 * c for c in rgb))
                node.emissiveColor.setValue(*(0.35 * c for c in rgb))
            elif isinstance(node, coin.SoBaseColor):
                node.rgb.setValue(*rgb)
            elif isinstance(node, coin.SoSeparator) and node.getNumChildren():
                # The edge overlay owns its line colour in a separate group.
                colour = node.getChild(0)
                if isinstance(colour, coin.SoBaseColor):
                    colour.rgb.setValue(*rgb)
        return rgb

    def _native_result(self, feature):
        """look-053d: as for the Pocket (extrudepm), the panel shows the cut result and not FreeCAD's red
        tool overlay, so the yellow volume is the only preview. Once per feature and panel: a later
        tick of the user's own boxes stays theirs."""
        mark = (feature.Name, id(self.view))
        if getattr(self, "_native_done", None) == mark or not _alive(self.view):
            return
        self._native_done = mark
        self._native_boxes = None
        try:
            final = self.view.findChild(QtWidgets.QCheckBox, "showFinalCheckBox")
            overlay = self.view.findChild(QtWidgets.QCheckBox, "showTransparentPreviewCheckBox")
            if final is not None and overlay is not None:
                # previewsw: SOLIDWORKS shows the part uncut under a cut's preview (shot 50)
                want = not _preview_sw()
                if final.isChecked() != want:
                    final.setChecked(want)
                if overlay.isChecked():
                    overlay.setChecked(False)
                self._native_boxes = (mark, overlay)
        except Exception as _fw_err:
            _fw_log("pmpreview.py:native_result", _fw_err)

    def _keep_native_off(self, feature):
        """Revolved Cut: revolvepm ticks the hidden overlay box again once an axis is picked. While the
        box stays hidden (nobody can tick it by hand) keep it off; a visible box is the user's."""
        boxes = getattr(self, "_native_boxes", None)
        if not boxes or boxes[0] != (feature.Name, id(self.view)):
            return
        overlay = boxes[1]
        try:
            if overlay.isChecked() and not overlay.isVisible():
                overlay.setChecked(False)
        except RuntimeError:
            self._native_boxes = None

    def _see_through(self):
        """The cut volume lets the part show through, and sits in place (no draw-over)."""
        from pivy import coin
        for node in self._style_nodes():
            if isinstance(node, coin.SoMaterial):
                # look-053b r2: the setting only with the SOLIDWORKS cut look (26.3+, CutPreviewSW)
                node.transparency = cut_transparency() if _cut_sw() else CUT_TRANSPARENCY
            elif isinstance(node, coin.SoDepthBuffer):
                node.test = True

    def faces(self):
        """How many faces are drawn (for checks)."""
        if self.overlay is None:
            return 0
        from pivy import coin
        n = 0
        sep = self.overlay.preview
        for i in range(sep.getNumChildren()):
            if isinstance(sep.getChild(i), coin.SoIndexedFaceSet):
                n += 1
        return n

    def clear(self):
        self._failed_key = None
        self._native_done = None      # review L1: a new panel (even for the same feature) sets the boxes again
        self._native_boxes = None
        if self.overlay is not None:
            try:
                self.overlay.remove()
            except Exception as _fw_err:
                _fw_log("pmpreview.py:190", _fw_err)
        self.overlay = None
        self.key = None
        self.kind = None

    def stop(self, *args):
        if _previews.get(id(self.view)) is self:
            _previews.pop(id(self.view))
        try:
            self.timer.stop()
        except Exception as _fw_err:
            _fw_log("pmpreview.py:199", _fw_err)
        self.clear()


_previews = {}


def install(view):
    if id(view) in _previews and _alive(_previews[id(view)].view):
        return
    _previews[id(view)] = Preview(view)


def show_now(view):
    """Prime the existing task view. The regular poll will reuse the same key."""
    preview = _previews.get(id(view))
    if preview is not None and preview.view is view and _alive(view):
        preview.poll()


def active():
    """The live preview drawn right now, or None (for checks)."""
    for p in _previews.values():
        if p.overlay is not None:
            return p
    return None
