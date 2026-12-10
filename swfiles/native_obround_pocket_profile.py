# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the circle and original top-face selection from a real FreeCAD blind Pocket."""
from dataclasses import dataclass
from math import dist, isclose, isfinite, pi

from .native_body_position import require
from .native_corner_pocket_author import _check_feature


@dataclass(frozen=True)
class PocketProfile:
    sketch_name: str
    pocket_name: str
    diameter_name: str
    center_xy_mm: tuple
    diameter_mm: float
    depth_mm: float
    support: str


def stack(body):
    return [o for o in body.Group if o.TypeId != "PartDesign::Plane"]


def top_face(pad):
    height = pad.Length.Value
    faces = ["Face"+str(i) for i, face in enumerate(pad.Shape.Faces,1)
             if face.Surface.TypeId == "Part::GeomPlane" and face.Vertexes and face.normalAt(0,0).z > 1-1e-9
             and all(abs(vertex.Point.z-height) < 1e-7 for vertex in face.Vertexes)]
    require(len(faces) == 1, "The source Pad must have one upper planar face")
    return faces[0]


def measure(body, *, following=()):
    import FreeCAD as App
    from swstyle.material import DEFAULT_UUID
    import Materials

    group = stack(body)
    require([obj.TypeId for obj in group[:4]] == ["Sketcher::SketchObject","PartDesign::Pad",
                                                 "Sketcher::SketchObject","PartDesign::Pocket"]
            and group[4:] == list(following),
            "Use a second circular sketch and one blind Pocket after the obround Pad")
    base_sk, pad, sk, pocket = group[:4]
    require(body.Tip == group[-1] and pocket.BaseFeature == pad and pad.Profile[0] == base_sk
            and pocket.Profile[0] == sk and not pocket.Suppressed and body.Placement.isIdentity(),
            "The new Pocket must cut its original Pad")
    _check_feature(pocket,sk)
    require(pocket.SideType == "One side" and pocket.Refine and not pocket.ReferenceAxis
            and pocket.Length.Value < pad.Length.Value and pocket.Length.Value > 0,
            "Use an ordinary blind Pocket ending inside the Pad")
    default = Materials.MaterialManager().getMaterial(DEFAULT_UUID)
    for item in (sk,pocket):
        require(not item.Label2 and item.ShapeMaterial.UUID == DEFAULT_UUID
                and item.ShapeMaterial.PhysicalProperties == default.PhysicalProperties,
                "The added Pocket has an unsupported material or description")
        require(all(21 not in item.getPropertyStatus(prop) or "Transient" in item.getTypeOfProperty(prop)
                    for prop in item.PropertiesList), "The added Pocket has an unsupported custom property")
    expected_face = top_face(pad)
    support = sk.AttachmentSupport
    require(len(support) == 1 and support[0][0] == pad and list(support[0][1]) == [expected_face]
            and sk.MapMode == "FlatFace" and sk.AttachmentOffset.isIdentity()
            and not sk.MapReversed and sk.MapPathParameter == 0 and not sk.ExternalGeometry and not sk.ExpressionEngine,
            "Attach the circular sketch to the original Pad's upper face")
    require(sk.GeometryCount == 1 and sk.Geometry[0].TypeId == "Part::GeomCircle" and not sk.getConstruction(0)
            and sk.ConstraintCount == 1, "Use a single circular profile with its driving diameter")
    circle = sk.Geometry[0]
    dim = sk.Constraints[0]
    center = sk.Placement.multVec(circle.Center)
    normal = sk.Placement.Rotation.multVec(App.Vector(*circle.Axis))
    diameter = sk.getDatum(0).Value
    require(dim.Type == "Diameter" and dim.First == 0 and not dim.FirstPos and dim.IsActive and sk.getDriving(0)
            and not sk.getVirtualSpace(0) and sk.getLabelPosition(0) == 10 and sk.getLabelDistance(0) == 10
            and abs(center.z-pad.Length.Value) < 1e-7 and dist(normal,(0,0,1)) < 1e-9
            and isfinite(diameter) and diameter > 0 and abs(2*circle.Radius-diameter)<1e-7,
            "The diameter must drive the original circle in the top-face sketch")
    depth = pocket.Length.Value
    expected_loss = pi*(diameter/2)**2*depth
    require(pocket.Shape.isValid() and len(pocket.Shape.Solids) == 1 and
            isclose(pad.Shape.Volume-pocket.Shape.Volume, expected_loss, rel_tol=1e-10, abs_tol=1e-6),
            "The circular Pocket must remove its full cylinder from the Pad")
    return PocketProfile(sk.Label,pocket.Label,dim.Name or "D1",(center.x,center.y),diameter,depth,expected_face)


def pattern_axis(pad, upper_edge=None):
    h = pad.Length.Value
    ends = upper_edge if upper_edge is not None else ((20,5,h),(0,5,h))
    matches = []
    for index,edge in enumerate(pad.Shape.Edges,1):
        if edge.Curve.TypeId != "Part::GeomLine" or len(edge.Vertexes) != 2:
            continue
        points = [vertex.Point for vertex in edge.Vertexes]
        if all(any(dist(point,end) < 1e-7 for point in points) for end in ends):
            # SOLIDWORKS repeats the cut opposite the stored upper line's
            # direction. An edited outline can tilt that selected edge.
            reverse=sum(edge.Curve.Direction[i]*(ends[0][i]-ends[1][i]) for i in range(3)) < 0
            matches.append((f"Edge{index}", reverse))
    require(len(matches) == 1, "The pattern needs the original straight upper edge of the obround")
    return matches[0]


def mirror_axis(body, plane):
    """Return the normal axis of the measured Top/Right datum in its local Body."""
    import FreeCAD as App
    if plane is None:
        return None
    if plane in body.Origin.OriginFeatures:
        return {"XZ_Plane": "y", "YZ_Plane": "x"}.get(getattr(plane, "Role", ""))
    if plane not in body.Group or plane.TypeId != "PartDesign::Plane" or plane.Placement.Base.Length > 1e-8:
        return None
    normal = plane.Placement.Rotation.multVec(App.Vector(0,0,1))
    if abs(abs(normal.y)-1) < 1e-10:
        return "y"
    if abs(abs(normal.x)-1) < 1e-10:
        return "x"
    return None


def eligible_pattern_mirror(body, pattern, plane, mirror=None):
    """Recognize the cut pattern on an obround before using the editable feature mirror."""
    from .native_corner_pattern_append import check_pattern_options
    from .native_obround_author_profile import _roles
    from .native_pattern_mirror import is_pattern_mirror

    if mirror_axis(body, plane) is None:
        return False
    group = stack(body)
    following = [pattern] if mirror is None else [pattern, mirror]
    if (group[4:] != following or (mirror is not None and not is_pattern_mirror(mirror))
            or [o.TypeId for o in group[:4]] != ["Sketcher::SketchObject", "PartDesign::Pad",
                                                "Sketcher::SketchObject", "PartDesign::Pocket"]):
        return False
    sketch, pad, _, pocket = group[:4]
    if (sketch.GeometryCount != 5 or pad.SideType != "One side" or not sketch.Placement.isIdentity()
            or list(pattern.Originals) != [pocket] or pattern.BaseFeature != pocket
            or pattern.Occurrences != 2 or pattern.Occurrences2 != 1 or pattern.Suppressed
            or pattern.Mode not in ("Extent", "Spacing") or not pattern.Placement.isIdentity()):
        return False
    try:
        _roles(sketch)
        check_pattern_options(pattern)
        if not pattern.Direction:
            return False
        owner, subs = pattern.Direction
        if owner != pad or len(subs) != 1 or not subs[0].startswith("Edge"):
            return False
        if (subs[0],pattern.Reversed) != pattern_axis(pad):
            return False
        measure(body, following=following)
    except (ValueError, RuntimeError):
        return False
    return True


def project_body(root, pad, additions):
    """Restore the original Body's links in the serialized fingerprint, without mutating the document."""
    links = root.find(".//Property[@name='Group']/LinkList")
    tip = root.find(".//Property[@name='Tip']/Link")
    names = tuple(obj.Name for obj in additions)
    require(links is not None and len(links) >= len(names)+1 and int(links.get("count")) == len(links)
            and tuple(link.get("value") for link in links[-len(names):]) == names
            and links[-len(names)-1].get("value") == pad.Name and tip is not None and tip.get("value") == names[-1],
            "The added sketch and Pocket must immediately follow the original Pad")
    last_indent = links[-1].tail
    del links[-len(names):]
    links[-1].tail = last_indent
    links.set("count",str(len(links)))
    tip.set("value",pad.Name)


def project_pad(root):
    visible = root.find(".//Property[@name='Visibility']/Bool")
    require(visible is not None and visible.get("value") in ("true","false"),
            "Missing original Pad visibility")
    # FreeCAD hides the previous tip when a Pocket becomes the new tip.
    visible.set("value","true")


def project_appended(normalizers, body, previous, following):
    """Fingerprint the source graph as it stood before the added features became the tip."""
    body_normalizer = normalizers[body.Name]
    prior_normalizer = normalizers.get(previous.Name)
    def original_body(root):
        body_normalizer(root)
        project_body(root, previous, following)
    def original_tip(root):
        if prior_normalizer:
            prior_normalizer(root)
        project_pad(root)
    normalizers.update({body.Name:original_body, previous.Name:original_tip})

