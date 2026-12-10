# SPDX-License-Identifier: LGPL-2.1-or-later
"""Editable body reflection, translation, rotation and origin scale."""

from itertools import permutations
from math import isfinite
import FreeCAD as App
import Part


BODY_ROLES = ("seed", "reflected")
COPY_ROLES = (*BODY_ROLES, "reflected_copy")
COMPOSED_KINDS = ("body_mirror", "move_copy_body", "uniform_scale")
ROTATION_AXES = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}


def translated(shape, vector):
    result = shape.copy()
    result.translate(vector)
    return result


def _body_rotation(axis, angle, pivot):
    if axis not in ROTATION_AXES or not isfinite(angle) or not all(map(isfinite, pivot)):
        raise ValueError("Use a finite angle about one model axis")
    return App.Placement(App.Vector(), App.Rotation(App.Vector(*ROTATION_AXES[axis]), angle), App.Vector(*pivot))


def matches_solid(first, second):
    if first is None or second is None or first.isNull() or second.isNull():
        return False
    if len(first.Faces) != len(second.Faces) or not first.isValid() or not second.isValid():
        return False
    want = second.Volume
    tolerance = max(1e-8, 1e-10*want)
    if abs(first.Volume-want) > tolerance:
        return False
    return first.cut(second).Volume + second.cut(first).Volume <= tolerance


def seed_reference(final, operation):
    bodies = final.Solids
    if "mirror_axis" in operation:
        axis = operation["mirror_axis"]
        normal = App.Vector(*(int(index==axis) for index in range(3)))
        if len(bodies)==2:
            seeds = [seed for seed,other in (bodies,bodies[::-1])
                     if getattr(seed.BoundBox,"XYZ"[axis]+"Min")>=-1e-8 and
                     matches_solid(seed.copy().mirror(App.Vector(),normal),other)]
            if len(seeds)==1:
                return seeds[0]
        raise ValueError("The saved mirror must contain a unique retained seed and reflected solid")
    if "uniform_factor" in operation:
        if len(bodies) == 1:
            return bodies[0].copy().scale(1/operation["uniform_factor"],App.Vector())
        raise ValueError("Scale requires one saved result solid")
    if "rotation_axis" in operation:
        if operation["copy"] or len(bodies) != 1 or any(operation["translation_mm"]):
            raise ValueError("The measured rotation requires one moved solid")
        axis, = [name for name, vector in ROTATION_AXES.items() if vector == tuple(operation["rotation_axis"])]
        undo = _body_rotation(axis, operation["rotation_deg"], operation["rotation_pivot_mm"]).inverse()
        return bodies[0].copy().transformShape(undo.toMatrix(), True, True)
    shift = App.Vector(*operation["translation_mm"])
    if not operation.get("copy"):
        if len(bodies) == 1:
            return translated(bodies[0],-shift)
        raise ValueError("Move Body requires one saved result solid")
    if len(bodies) != 2:
        raise ValueError("Copy Body requires two saved result solids")
    seeds = [base for base,other in (bodies,bodies[::-1]) if matches_solid(translated(base,shift),other)]
    if len(seeds) != 1:
        raise ValueError("Saved Copy Body solids do not identify one translated seed")
    return seeds[0]


def matches_result(result, reference, operation):
    return matches_body_set(result,reference,2 if operation.get("copy") else 1)


def matches_body_set(result, reference, expected_count):
    if result is None or result.isNull() or not result.isValid():
        return False
    actual, wanted = result.Solids, reference.Solids
    if expected_count not in (1,2,3) or len(actual) != expected_count or len(wanted) != expected_count:
        return False
    return any(all(matches_solid(left,right) for left,right in zip(actual,order,strict=True))
               for order in permutations(wanted))


def _recover_lineages(unscaled, axis, shift, keep_reflected):
    normal = App.Vector(*(int(index == axis) for index in range(3)))
    for seed, *others in permutations(unscaled):
        if getattr(seed.BoundBox,"XYZ"[axis]+"Min") < -1e-8:
            continue
        moved = others[-1]
        reflected = others[0] if keep_reflected else translated(moved,-shift)
        if not matches_solid(seed.copy().mirror(App.Vector(),normal),reflected):
            continue
        if keep_reflected and not matches_solid(translated(reflected,shift),moved):
            continue
        yield seed,reflected,moved


def composed_references(final, operations):
    """Recover the seed and intermediate exact shapes of the measured three operations."""
    if len(operations) != 3 or tuple(item.get("kind") for item in operations) != COMPOSED_KINDS:
        raise ValueError("Expected Body Mirror, selected Move or Copy, and origin Scale")
    mirror, move, scale = operations
    keep_reflected = move["copy"]
    roles = COPY_ROLES if keep_reflected else BODY_ROLES
    if (len(mirror["parents"]) != 2 or move["parents"] != [mirror["name"]] or scale["parents"] != [move["name"]]
            or tuple(move["selected_body_roles"]) != ("reflected",) or type(keep_reflected) is not bool
            or sorted(scale["selected_body_roles"]) != sorted(roles)):
        raise ValueError("The composed body operations lost their ordered features or native selections")
    axis = mirror["mirror_axis"]
    vector = move["translation_mm"]
    factor = scale["uniform_factor"]
    solids = final.Solids
    if (type(axis) is not int or not 0 <= axis <= 2 or len(vector) != 3 or not all(map(isfinite,vector))
            or not isfinite(factor) or factor <= 0 or len(solids) != len(roles)
            or not all(solid.isValid() and solid.isClosed() for solid in solids)):
        raise ValueError("Invalid composed body parameters or saved solid count")

    shift = App.Vector(*vector)
    unscaled = [solid.copy().scale(1/factor,App.Vector()) for solid in solids]
    candidates = list(_recover_lineages(unscaled,axis,shift,keep_reflected))
    if len(candidates) != 1:
        raise ValueError("The saved solids do not identify a unique reflected Move or Copy selection")
    seed, reflected, moved = candidates[0]
    positioned = [seed,reflected,moved] if keep_reflected else [seed,moved]
    stages = {mirror["name"]:Part.makeCompound([seed,reflected]),
              move["name"]:Part.makeCompound(positioned),
              scale["name"]:final}
    return seed, stages


def _add_body_selection(feature, selection):
    if selection is not None:
        feature.addProperty("App::PropertyStringList", "SelectedBodyRoles", "Body transformation",
                            "Body identities inherited from the native Mirror and Move selections")
        feature.SelectedBodyRoles = list(selection)
        feature.setEditorMode("SelectedBodyRoles", 1)


def _compound_solids(shape, expected_count):
    # The composing proxies emit the seed and reflected lineage as ordered,
    # direct compound children. Never choose from position or topology indices.
    children = shape.childShapes()
    if (shape.ShapeType != "Compound" or len(children) != expected_count
            or any(solid.ShapeType != "Solid" for solid in children)):
        raise ValueError("The retained and transformed body roles disagree with the source compound")
    return children


def rotation_vertex_name(source, point_mm):
    point = App.Vector(*point_mm)
    candidates = [f"Vertex{index}" for index, vertex in enumerate(source.Shape.Vertexes, 1)
                  if (vertex.Point - point).Length < 1e-7]
    if len(candidates) != 1:
        raise ValueError("Expected one native rotation vertex on the editable Cut")
    return candidates[0]


def rotation_vertex_point(feature):
    source, subnames = feature.RotationVertex
    if source is None or source != feature.BaseFeature or source.TypeId != "PartDesign::Pocket" or len(subnames) != 1:
        raise ValueError("The rotation origin must resolve to one vertex of the original Cut")
    vertex = source.Shape.getElement(subnames[0])
    if not isinstance(vertex, Part.Vertex) or vertex.isNull() or not all(map(isfinite, vertex.Point)):
        raise ValueError("The original rotation vertex disappeared from the Cut")
    return vertex.Point


class MoveCopyBody:
    def __init__(self, feature, vector, keep_original, *, selection=None, rotation=None, vertex=None):
        feature.addProperty("App::PropertyVectorDistance", "Translation", "Body transformation",
                            "Translation along the model X, Y and Z axes")
        feature.addProperty("App::PropertyBool", "KeepOriginal", "Body transformation",
                            "Keep the source solid alongside the translated copy")
        feature.Translation = App.Vector(*vector)
        feature.KeepOriginal = keep_original
        _add_body_selection(feature,selection)
        if rotation is not None:
            axis, = [name for name, direction in ROTATION_AXES.items()
                     if direction == tuple(rotation["rotation_axis"])]
            angle = rotation["rotation_deg"]
            feature.addProperty("App::PropertyEnumeration", "RotationAxis", "Body transformation",
                                "Native rotation axis in model coordinates")
            feature.RotationAxis = list(ROTATION_AXES)
            feature.RotationAxis = axis
            feature.addProperty("App::PropertyVectorDistance", "RotationPivot", "Body transformation",
                                "Native point on the rotation axis in model coordinates")
            feature.RotationPivot = App.Vector(*rotation["rotation_pivot_mm"])
            feature.addProperty("App::PropertyAngle", "RotationAngle", "Body transformation",
                                "Signed rotation about the native axis and pivot")
            feature.RotationAngle = angle
            if vertex is not None:
                feature.addProperty("App::PropertyLinkSub", "RotationVertex", "Body transformation",
                                    "Upstream Cut vertex selected as the native rotation origin")
                feature.RotationVertex = vertex
                for name in ("RotationVertex", "RotationPivot"):
                    feature.setEditorMode(name, 1)
            for name in ("Translation", "KeepOriginal"):
                feature.setEditorMode(name, 1)
        feature.Proxy = self

    def execute(self, feature):
        base = feature.BaseFeature
        if base is None or base.Shape.isNull():
            feature.Shape = Part.Shape()
            raise ValueError("Move/Copy Body requires one source solid")
        selection = tuple(getattr(feature,"SelectedBodyRoles",()))
        if "RotationAngle" in feature.PropertiesList:
            angle = feature.RotationAngle.Value
            try:
                bound = "RotationVertex" in feature.PropertiesList
                pivot = rotation_vertex_point(feature) if bound else feature.RotationPivot
                if selection or feature.KeepOriginal or feature.Translation.Length != 0:
                    raise ValueError("The measured rotation requires one moved solid")
                matrix = _body_rotation(str(feature.RotationAxis), angle, pivot).toMatrix()
            except (TypeError, ValueError, Part.OCCError):
                feature.Shape = Part.Shape()
                raise
            if bound and (feature.RotationPivot - pivot).Length > 1e-10:
                feature.RotationPivot = pivot
        else:
            matrix = App.Placement(feature.Translation,App.Rotation()).toMatrix()
        if selection:
            if selection != ("reflected",) or not isinstance(getattr(base,"Proxy",None),BodyMirror):
                feature.Shape = Part.Shape()
                raise ValueError("The composed Move or Copy requires only the reflected body")
            seed, reflected = _compound_solids(base.Shape,2)
            moved = reflected.copy().transformShape(matrix,True,True)
            feature.Shape = Part.makeCompound([seed,reflected,moved] if feature.KeepOriginal else [seed,moved])
            return
        if len(base.Shape.Solids) != 1:
            feature.Shape = Part.Shape()
            raise ValueError("Move/Copy Body requires one source solid")
        # Copy the transformed topology with a neutral feature placement.
        moved = base.Shape.copy().transformShape(matrix,True,True)
        feature.Shape = Part.makeCompound([base.Shape,moved]) if feature.KeepOriginal else moved

    def dumps(self):
        return None

    def loads(self, _state):
        pass


class UniformScale:
    def __init__(self, feature, factor, *, selection=None):
        feature.addProperty("App::PropertyFloat", "Factor", "Body transformation", "Uniform scale about the origin")
        feature.Factor = factor
        _add_body_selection(feature,selection)
        feature.Proxy = self

    def execute(self, feature):
        base = feature.BaseFeature
        if base is None or base.Shape.isNull():
            feature.Shape = Part.Shape()
            raise ValueError("Scale requires one source solid")
        if not isfinite(feature.Factor) or feature.Factor <= 0:
            feature.Shape = Part.Shape()
            raise ValueError("Use a positive finite Scale factor")
        selection = tuple(getattr(feature,"SelectedBodyRoles",()))
        if selection:
            roles = COPY_ROLES if getattr(base,"KeepOriginal",False) else BODY_ROLES
            if (sorted(selection) != sorted(roles) or not isinstance(getattr(base,"Proxy",None),MoveCopyBody)
                    or list(getattr(base,"SelectedBodyRoles",())) != ["reflected"]):
                feature.Shape = Part.Shape()
                raise ValueError("The composed origin Scale requires every prior body role")
            feature.Shape = Part.makeCompound([solid.copy().scale(feature.Factor,App.Vector())
                                               for solid in _compound_solids(base.Shape,len(roles))])
            return
        if len(base.Shape.Solids) != 1:
            feature.Shape = Part.Shape()
            raise ValueError("Scale requires one source solid")
        feature.Shape = base.Shape.copy().scale(feature.Factor,App.Vector())

    def dumps(self):
        return None

    def loads(self, _state):
        pass


class BodyMirror:
    def __init__(self, feature, plane):
        feature.addProperty("App::PropertyLink", "MirrorPlane", "Body transformation", "Datum plane for the reflected copy")
        feature.MirrorPlane = plane
        feature.Proxy = self

    def execute(self, feature):
        base = feature.BaseFeature
        plane = feature.MirrorPlane
        if base is None or base.Shape.isNull() or len(base.Shape.Solids)!=1 or plane is None:
            feature.Shape = Part.Shape()
            raise ValueError("Body Mirror requires one source solid and one plane")
        if plane.TypeId!="PartDesign::Plane":
            feature.Shape = Part.Shape()
            raise ValueError("Select a datum plane for Body Mirror")
        placement = plane.Placement
        normal = placement.Rotation.multVec(App.Vector(0,0,1))
        seed, = base.Shape.Solids
        reflected = seed.copy().mirror(placement.Base,normal)
        feature.Shape = Part.makeCompound([seed,reflected])

    def dumps(self):
        return None

    def loads(self, _state):
        pass
