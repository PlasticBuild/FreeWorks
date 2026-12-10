"""Open the measured SOLIDWORKS legacy circular emboss as editable FreeCAD features."""

from dataclasses import dataclass
from hashlib import sha256
from math import isclose, pi, sqrt
from pathlib import Path
from xml.etree import ElementTree


STOCK_SHA256 = "72ccc72ecc5bb168607f87b178ac1fd599124c03a7f613ee159600f34ab17a9d"
STOCK_SIZE = 118199
RESOLVED = "Contents/Config-42-ResolvedFeatures"
PARTITION = "Contents/Config-42-Partition"


def require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True)
class Emboss:
    source: Path
    source_hash: str
    base_width: float
    base_height: float
    base_length: float
    base_centerline: tuple
    diameter: float
    depth: float
    inside: float
    outside: float
    cut_u: tuple
    cut_normal: tuple
    cut_origin: tuple
    orientation_u: tuple
    forming_normal: tuple
    insertion_point: tuple
    stop_radius: float
    stop_face_id: int
    reference: object


def _plane(transmit, face):
    surface = transmit[face["surface"]]
    require(surface.type == 50, "Expected an analytic support plane")
    return surface


def _match_disk_point(point, axis):
    from FreeCAD import Vector

    p, n = Vector(*point) * 1000, Vector(*axis)
    return p.dot(n) * n


def _axes_placement(origin, u_axis, normal):
    import FreeCAD as App

    x, z = App.Vector(*u_axis), App.Vector(*normal)
    return App.Placement(App.Vector(*origin), App.Rotation(x, z.cross(x), z, "ZXY"))


def read(path):
    """Recover source dimensions, compact profiles, support and native geometry."""
    from swfiles.sldtree import legacy_markers, reader
    from swfiles.sw2fc import partition, xt
    from swfiles.sw2fc.build import Log, build_all
    from . import emboss_writer

    path = Path(path).resolve()
    require(path.suffix.casefold() == ".sldftp" and 0 < path.stat().st_size <= 256 * 1024,
            "Only the measured legacy circular-emboss .SLDFTP is supported")
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest == STOCK_SHA256:
        require(len(raw) == STOCK_SIZE, "Unexpected stock circular-emboss size")
        version, support_starts = "13000", (16239, 33208, 40459)
    else:
        try:
            layout = emboss_writer.known_layout(raw)
        except (KeyError, ValueError):
            layout = None
        require(layout is not None, "Only the measured legacy circular-emboss .SLDFTP is supported")
        version = "17000"
        support_starts = (16895, 36793 + layout.history_shift, 44444 + layout.history_shift)
    family, streams = reader.read_streams(raw)
    manifest = ElementTree.fromstring(streams["swXmlContents/Features"])
    model, = manifest.findall(".//{*}swModel")
    require(family == "modern" and manifest.get("swVersion") == version
            and model.get("swConfigurationId") == "42" and RESOLVED in streams,
            "Unexpected archive family or active forming-tool configuration")
    resolved = streams[RESOLVED]
    names = reader.read_names(resolved)
    offsets = {record.value: record.offset for record in names if record.object_id is not None}
    tree = reader.read_tree(str(path))
    require(tree is not None, "Could not read the archived forming-tool feature tree")
    features = {item["name"]: item for item in tree["features"]}
    expected = {
        "Sketch1": "ProfileFeature", "Base-Extrude": "Extrusion", "Sketch3": "ProfileFeature",
        "Boss-Extrude1": "Extrusion", "Fillet": "Fillet", "Sketch4": "ProfileFeature",
        "Cut-Extrude1": "Cut", "Fillet2": "Fillet", "Orientation sketch": "ProfileFeature",
    }
    for name, kind in expected.items():
        require(features[name]["type"] == kind and not features[name]["suppressed"],
                f"Unexpected native feature {name}")

    def dimension(feature, name):
        value, = [d["system_value"] for d in features[feature]["dimensions"]
                  if d["name"] == f"{name}@{feature}"]
        return value * 1000

    sketches = {s.owner_offset: s for s in legacy_markers.read_legacy_sketches(resolved, names, [])}

    def profile(name, kind, count, construction):
        items = [item for item in sketches[offsets[name]].segments
                 if bool(item["construction"]) == construction]
        require(len(items) == count and all(item["kind"] == kind for item in items),
                f"Unexpected compact native profile {name}")
        return items

    def sizes(lines):
        xy = [point for line in lines for point in (line["start"], line["end"])]
        x0, x1 = min(p[0] for p in xy), max(p[0] for p in xy)
        y0, y1 = min(p[1] for p in xy), max(p[1] for p in xy)
        require(all(point[2] == 0 for point in xy) and y0 == 0 and x0 == -x1
                and len({tuple(p) for p in xy}) == 4, "Expected an origin-based rectangular profile")
        return x1 - x0, y1

    width, height = sizes(profile("Sketch1", "line", 4, False))
    trim_width, trim_height = sizes(profile("Sketch4", "line", 4, False))
    auxiliary, = profile("Sketch1", "line", 1, True)
    require(auxiliary["start"][0] == auxiliary["end"][0] == 0, "Unexpected stock sketch axis")
    boss, = profile("Sketch3", "arc", 1, False)
    orientation, = profile("Orientation sketch", "arc", 1, False)
    external, = profile("Orientation sketch", "arc", 1, True)
    require(all(arc["full_circle"] for arc in (boss, orientation, external))
            and boss["center"] == orientation["center"] == external["center"] == [0, 0, 0]
            and isclose(orientation["radius"], external["radius"], abs_tol=1e-10),
            "Unexpected circular sketch references")
    length = features["Base-Extrude"]["depth"]
    diameter = dimension("Sketch3", "Diameter")
    require(features["Base-Extrude"]["end"] == "mid_plane"
            and features["Boss-Extrude1"]["end"] == "blind"
            and isclose(boss["radius"] * 2, diameter, abs_tol=1e-12)
            and (trim_width, trim_height) == (length, height),
            "Stock/trim profile sizes or emboss modes disagree")

    supports = partition.sections(resolved)
    require(len(supports) == 3 and all(partition.kind_of(s) == "part" for s in supports),
            "Expected three cached support-face snapshots")
    support_owners = ("Sketch3", "Sketch4", "Orientation sketch")
    for owner, start in zip(support_owners, support_starts, strict=True):
        require(resolved[start:start + 16] == partition.GUID and offsets[owner] < start,
                f"The {owner} support snapshot moved")
    planes = []
    for raw_support in supports:
        model = xt.parse(raw_support, binary=True)
        face, = model.of_type(14)
        planes.append(_plane(model, face))
    boss_normal, cut_normal, forming_normal = (tuple(item["normal"]) for item in planes)
    require((boss_normal, cut_normal, forming_normal) ==
            ((0, 1, 0), (1, 0, 0), (0, -1, 0)), "Unexpected native sketch supports")
    cut_origin = _match_disk_point(planes[1]["pvec"], cut_normal)
    insertion = _match_disk_point(planes[2]["pvec"], forming_normal)
    require(isclose(cut_origin.x * 2, width, abs_tol=1e-10) and insertion.Length == 0,
            "Support plane no longer matches the trim and orientation profiles")

    primary = partition.sections(streams[PARTITION])[0]
    require(partition.kind_of(primary) == "partition", "Expected native active geometry")
    decoded = xt.parse(primary, binary=True)
    log = Log(False)
    solids, builder = build_all(decoded, log=log)
    (reference, kind, _), = solids
    colours, _ = builder.colour_attributes()
    native_faces = decoded.of_type(14)
    require(kind == "solid" and reference.isValid() and len(native_faces) == len(reference.Faces) == 4
            and set(colours.values()) == {(1, 1, 0)},
            "Expected one solid with four yellow legacy faces")
    stop, = [face for face in native_faces if decoded[face["surface"]].type == 50
             and _plane(decoded, face)["normal"] == list(forming_normal)
             and _match_disk_point(_plane(decoded, face)["pvec"], forming_normal) == insertion
             and face["sense"] == "-"]
    centerline = (tuple(auxiliary["start"]), tuple(auxiliary["end"]))
    depth = dimension("Boss-Extrude1", "Emboss Depth")
    inside = dimension("Fillet", "Inside Fillet Radius")
    outside = dimension("Fillet2", "Outside Fillet Radius")
    require(4.75 <= depth <= 5.375 and (diameter, inside, outside) == (50, 3, 5),
            "Only the measured legacy circular-emboss dimensions are supported")
    validate_shape(reference, analytic_shape(diameter / 2, depth, inside, outside))
    return Emboss(path, digest, width, height, length, centerline, diameter, depth, inside, outside,
                  tuple(planes[1]["x_axis"]), cut_normal, tuple(cut_origin),
                  tuple(planes[2]["x_axis"]), forming_normal, tuple(insertion),
                  orientation["radius"], stop["node_id"], reference)


def _rectangle(sketch, width, height):
    from FreeCAD import Vector
    import Part
    from Sketcher import Constraint

    x = width / 2
    corners = [Vector(-x, 0, 0), Vector(x, 0, 0), Vector(x, height, 0), Vector(-x, height, 0)]
    sketch.addGeometry([Part.LineSegment(corners[i], corners[(i + 1) % 4]) for i in range(4)], False)
    sketch.addConstraint([Constraint("Coincident", i, 2, (i + 1) % 4, 1) for i in range(4)])
    sketch.addConstraint([Constraint("Horizontal" if i % 2 == 0 else "Vertical", i) for i in range(4)])
    sketch.addConstraint(Constraint("PointOnObject", 0, 1, -1))
    for name, constraint in (
        ("Span", Constraint("Distance", 0, width)),
        ("Thickness", Constraint("Distance", 1, height)),
        ("Left", Constraint("DistanceX", 0, 1, -x)),
    ):
        index = sketch.addConstraint(constraint)
        sketch.renameConstraint(index, name)
    sketch.setExpression("Constraints.Left", "-Constraints.Span / 2")
    require(sketch.solve() == 0, "The rectangular FreeCAD profile did not solve")


def _body_feature(body, type_name, name, label):
    obj = body.newObject(type_name, name)
    obj.Label = label
    return obj


def _assert_solid(obj, faces=None):
    solid = obj.Shape
    require(not solid.isNull() and len(solid.Solids) == 1 and solid.isValid()
            and (faces is None or len(solid.Faces) == faces),
            f"{obj.Label} did not recompute as the expected solid")
    return solid


def _circle_edge(shape, y):
    candidates = [index for index, edge in enumerate(shape.Edges, 1)
                  if edge.Curve.TypeId == "Part::GeomCircle"
                  and isclose(edge.CenterOfMass.y, y, abs_tol=1e-7)
                  and len(edge.Vertexes) == 1]
    index, = candidates
    return f"Edge{index}"


def _fillet(doc, body, base, name, label, radius, ordinate):
    fillet = _body_feature(body, "PartDesign::Fillet", name, label)
    fillet.Base = (base, [_circle_edge(base.Shape, ordinate)])
    fillet.Radius = radius
    doc.recompute()
    _assert_solid(fillet)
    base.Visibility = False
    return fillet


def _plane_at(shape, point, outward):
    import Part

    point = Part.Vertex(point)
    matches = [(i, face) for i, face in enumerate(shape.Faces, 1)
               if face.Surface.TypeId == "Part::GeomPlane"
               and face.normalAt(0, 0).dot(outward) > 0.999999
               and face.distToShape(point)[0] < 1e-6]
    (i, face), = matches
    return f"Face{i}", face


def stopping_face(shape, insertion, normal):
    return _plane_at(shape, insertion, -normal)


def _bind_support(sketch, source, at, outward):
    face, _ = _plane_at(source.Shape, at, outward)
    sketch.addProperty("App::PropertyLinkSub", "NativeSupport", "Source archive")
    sketch.NativeSupport = (source, [face])


def open_tool(path, *, measured=None):
    """Open the measured legacy tool as sketches, pads, fillets and a base trim."""
    import FreeCAD as App
    import Part
    from Sketcher import Constraint

    source = read(path) if measured is None else measured
    doc = App.newDocument("CircularEmboss")
    doc.Label = source.source.stem
    try:
        body = doc.addObject("PartDesign::Body", "ToolBody")
        base_profile = _body_feature(body, "Sketcher::SketchObject", "Sketch1", "Sketch1")
        _rectangle(base_profile, source.base_width, source.base_height)
        axis = base_profile.addGeometry(Part.LineSegment(*(App.Vector(*p) for p in source.base_centerline)), True)
        base_profile.addConstraint(Constraint("Block", axis))
        base = _body_feature(body, "PartDesign::Pad", "BaseExtrude", "Base-Extrude")
        base.Profile = base_profile
        base.Length = source.base_length
        base.SideType = "Symmetric"
        doc.recompute()
        _assert_solid(base, 6)
        base_profile.Visibility = False

        emboss_profile = _body_feature(body, "Sketcher::SketchObject", "Sketch3", "Sketch3")
        emboss_profile.Placement = _axes_placement((0, 0, 0), (1, 0, 0), source.forming_normal)
        _bind_support(emboss_profile, base, App.Vector(), App.Vector(*source.forming_normal))
        emboss_profile.addGeometry(Part.Circle(App.Vector(), App.Vector(0, 0, 1), source.diameter / 2), False)
        emboss_profile.addConstraint(Constraint("Coincident", 0, 3, -1, 1))
        idx = emboss_profile.addConstraint(Constraint("Diameter", 0, source.diameter))
        emboss_profile.renameConstraint(idx, "Diameter")
        emboss = _body_feature(body, "PartDesign::Pad", "BossExtrude1", "Boss-Extrude1")
        emboss.Profile = emboss_profile
        emboss.Length = source.depth
        doc.recompute()
        _assert_solid(emboss, 8)
        base.Visibility = emboss_profile.Visibility = False

        inside = _fillet(doc, body, emboss, "Fillet", "Fillet", source.inside, -source.depth)
        # OCCT must roll the outside fillet against the temporary stock before it
        # is removed. The legacy file's history lists the trim before Fillet2.
        outside = _fillet(doc, body, inside, "Fillet2", "Fillet2", source.outside, 0)
        trim_profile = _body_feature(body, "Sketcher::SketchObject", "Sketch4", "Sketch4")
        trim_profile.Placement = _axes_placement(source.cut_origin, source.cut_u, source.cut_normal)
        _bind_support(trim_profile, base, App.Vector(source.cut_origin[0], source.base_height / 2, 0),
                      App.Vector(*source.cut_normal))
        trim_profile.setExpression("Placement.Base.x", "Sketch1.Constraints.Span / 2")
        _rectangle(trim_profile, source.base_length, source.base_height)
        trim_profile.setExpression("Constraints.Span", "BaseExtrude.Length")
        trim_profile.setExpression("Constraints.Thickness", "Sketch1.Constraints.Thickness")
        cut = _body_feature(body, "PartDesign::Pocket", "CutExtrude1", "Cut-Extrude1")
        cut.Profile = trim_profile
        cut.Type = "ThroughAll"
        doc.recompute()
        result = _assert_solid(cut, 4)
        outside.Visibility = trim_profile.Visibility = False

        orientation = _body_feature(body, "Sketcher::SketchObject", "OrientationSketch", "Orientation sketch")
        orientation.Placement = _axes_placement(source.insertion_point, source.orientation_u, source.forming_normal)
        insertion, normal = App.Vector(*source.insertion_point), App.Vector(*source.forming_normal)
        face, stop = stopping_face(result, insertion, normal)
        ring, = stop.Edges
        boundary, = [f"Edge{i}" for i, edge in enumerate(result.Edges, 1) if edge.isSame(ring)]
        require(isclose(sqrt(stop.Area / pi), source.stop_radius, abs_tol=1e-5),
                "The stopping-face rim differs from the native orientation sketch")
        orientation.addProperty("App::PropertyLinkSub", "SourceBoundary", "Forming tool")
        orientation.SourceBoundary = (cut, [boundary])
        orientation.addGeometry(Part.Circle(App.Vector(), App.Vector(0, 0, 1), source.stop_radius), False)
        orientation.addConstraint(Constraint("Coincident", 0, 3, -1, 1))
        idx = orientation.addConstraint(Constraint("Radius", 0, source.stop_radius))
        orientation.renameConstraint(idx, "PlacementRadius")
        orientation.setExpression(
            "Constraints.PlacementRadius",
            "Sketch3.Constraints.Diameter / 2 - Fillet.Radius + "
            "sqrt((Fillet.Radius + Fillet2.Radius)^2 - (BossExtrude1.Length - Fillet.Radius - Fillet2.Radius)^2)",
        )
        body.Tip = cut
        orientation.Visibility = False

        roles = doc.addObject("App::FeaturePython", "FormingToolRoles")
        roles.Label = "Forming tool placement"
        roles.addProperty("App::PropertyLinkSub", "StoppingFace", "Forming tool")
        roles.addProperty("App::PropertyLinkSubList", "FacesToRemove", "Forming tool")
        roles.addProperty("App::PropertyLink", "OrientationSketch", "Forming tool")
        roles.addProperty("App::PropertyVector", "InsertionPoint", "Forming tool")
        roles.addProperty("App::PropertyVector", "FormingDirection", "Forming tool")
        roles.addProperty("App::PropertyInteger", "NativeStoppingFaceId", "Source archive")
        roles.InsertionPoint = insertion
        roles.FormingDirection = normal
        roles.StoppingFace = (cut, [face])
        roles.FacesToRemove = []
        roles.OrientationSketch = orientation
        roles.NativeStoppingFaceId = source.stop_face_id
        roles.setEditorMode("NativeStoppingFaceId", 1)
        doc.Meta = {**doc.Meta, "NativeFormingToolSHA256": source.source_hash,
                    "NativeLegacyFormingTool": str(source.source)}
        doc.recompute()
        require(all(item.FullyConstrained for item in (base_profile, emboss_profile, trim_profile, orientation)),
                "The forming tool has an underconstrained driving profile")
        validate_shape(result, source.reference)
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def validate_shape(result, reference):
    require(result.isValid() and reference.isValid() and len(result.Solids) == len(reference.Solids) == 1
            and len(result.Faces) == len(reference.Faces) == 4
            and isclose(result.Volume, reference.Volume, abs_tol=0.0005)
            and isclose(result.Area, reference.Area, abs_tol=0.002),
            "The editable geometry does not match the independent solid")
    for expected in reference.Faces:
        matched = [face for face in result.Faces
                   if isclose(face.Area, expected.Area, abs_tol=0.002)
                   and (face.CenterOfMass - expected.CenterOfMass).Length < 0.0001]
        require(len(matched) == 1, "A face does not match its independent shape")


def analytic_shape(radius, depth, inside, outside):
    """Independent analytic meridian using the tangent fillet circles."""
    import Part
    from FreeCAD import Vector

    tip = Vector(radius - inside, inside - depth, 0)
    delta_y = -outside - tip.y
    root = Vector(tip.x + sqrt((inside + outside)**2 - delta_y**2), -outside, 0)
    join = root + (tip - root) * (outside / (inside + outside))
    entry, exit = Vector(root.x, 0, 0), Vector(tip.x, -depth, 0)

    def tangent_arc(c, a, b):
        midpoint = c + ((a - c) + (b - c)).normalize() * (a - c).Length
        return Part.Arc(a, midpoint, b).toShape()

    axis_tip = Vector(0, -depth, 0)
    edges = [Part.makeLine(Vector(), entry), tangent_arc(root, entry, join),
             tangent_arc(tip, join, exit), Part.makeLine(exit, axis_tip),
             Part.makeLine(axis_tip, Vector())]
    return Part.Face(Part.Wire(edges)).revolve(Vector(), Vector(0, 1, 0), 360)
