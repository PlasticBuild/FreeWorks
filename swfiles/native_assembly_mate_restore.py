# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve measured standalone mate operands to FreeCAD component geometry."""

from pathlib import Path, PureWindowsPath
from json import dumps, loads
from struct import error as StructError, pack, unpack_from
from types import SimpleNamespace
from xml.etree.ElementTree import ParseError, fromstring

import FreeCAD as App
import Part

from swstyle import asmcore

from . import native_assembly_mate_records as records, native_labels
from .native_mates import MATES_STREAM, PLANES, _origin_plane
from .sldtree.container import read_streams


_TOL_MM = 1e-4
_AXIS_TOL = 1e-7
SUPPORT = "FwNativeMateSupport"


def read(path, tree):
    from .native_ujoint_paths import fixed_components

    source = Path(path)
    named = source.name.casefold() in records.PROFILES
    if not named and (len(tree.children) != 2 or any(child.doc_type != "PART" for child in tree.children)):
        return None
    _, streams = read_streams(source.read_bytes())
    payload = streams.get(MATES_STREAM, b"")
    if named:
        mates = records.decode(payload, tree, source.name)
        return (mates, fixed_components(streams, source.name)) if mates else None
    from .native_concentric_mates import decode as legacy
    if legacy(payload) is not None:
        return None
    mates = records.decode_plane_and_concentric(payload, tree) or records.decode_single_concentric(payload, tree)
    if mates is None:
        return None
    try:
        return mates, flat_grounding(streams, tree)
    except (KeyError, ParseError, StructError, TypeError) as exc:
        raise ValueError("Incomplete native grounding records") from exc


def flat_grounding(streams, tree):
    """Cross-check the grounding flag against the native component and configuration IDs."""
    from .native_complex_assembly_records import CONFIG, MANAGER, SCHEMA, TREE, require, wide

    xml = fromstring(streams[TREE])
    files = {node.get("id"): node for node in xml.findall(f"{SCHEMA}swHeader/{SCHEMA}swFile")}
    models = {node.get("id"): node for node in xml.findall(f"{SCHEMA}swModelList/{SCHEMA}swModel")}
    owner, = (node for node in models.values() if node.get("swName") == tree.name
              and files[node.get("swFileRef")].get("swDocType") == "ASSEMBLY")
    config, manager = streams[CONFIG], streams[MANAGER]
    require(records.read_classes(config)[:1] == [(0, "moAssembly_c")], "Missing native assembly configuration record")
    expected = {f"{child.name}-{child.instance}": child for child in tree.children}
    found = set()
    fixed = []
    for row in owner.findall(f"{SCHEMA}swReference"):
        alias = f"{row.get('swName')}-{row.get('swReferenceNumber')}"
        identifier = int(row.get("swID"))
        model = models[row.get("swModelRef")]
        child = expected[alias]
        configuration = row.get("swConfigurationName")
        require(alias not in found and row.get("swFlexible") == row.get("swSuppressed") == "NO"
                and model.get("swConfigurationName") == configuration == child.config_name,
                "The direct mate occurrence changed configuration or state")
        found.add(alias)
        token = wide(alias)
        require(config.count(token) == 2 and manager.count(token) == 1,
                "The occurrence is missing its native component records")
        start = config.index(token) + len(token)
        stop = config.index(token, start)
        manager_at = manager.index(token)
        require(config[start:start + 12] == pack("<7xBI", 0x40, identifier)
                and unpack_from("<I", config, stop - 6)[0] == identifier
                and manager[manager_at - 6:manager_at] == pack("<IH", identifier, 0x8017),
                "The occurrence identities disagree across native streams")
        marker = wide(configuration)
        require(config.count(marker, start, stop) == 1, "The component configuration owner is ambiguous")
        config_at = config.index(marker, start, stop)
        _, form, ground, revision = unpack_from("<HHHI", config, config_at - 10)
        config_id, = unpack_from("<H", config, config_at + len(marker))
        stamp, = unpack_from("<I", config, config_at + len(marker) + 10)
        # A native resave can advance the model's XML revision separately from the occurrence record.
        require(form in (1, 3, 4) and ground in (0, 1) and revision > 0
                and config_id == child.config_id == int(model.get("swConfigurationId"))
                and stamp == int(row.get("swTransformStamp")), "Native grounding records disagree")
        if ground:
            fixed.append((identifier, alias))
    require(found == expected.keys(), "The saved grounding records do not cover the direct occurrences")
    return tuple(sorted(fixed))


def _by_label(components, label):
    matches = [component for component in components if component.Label.casefold() == label.casefold()]
    if len(matches) != 1:
        raise ValueError(f"Component occurrence {label} does not resolve uniquely")
    return matches[0]


def _component_path(links, names):
    root = definition = visible = _by_label(links, names[0])
    path = []
    for label in names[1:]:
        if not asmcore.is_subassembly(definition) or not visible.Rigid:
            raise ValueError(f"The nested mate needs a rigid occurrence of {definition.Label}")
        definition = _by_label(asmcore.components(definition.LinkedObject), label)
        # AssemblyLink builds its own visible children, each linked to the
        # corresponding child of the assembly definition. Solver paths use
        # the visible instance names.
        matches = [child for child in asmcore.components(visible) if child.LinkedObject == definition]
        if len(matches) != 1:
            raise ValueError(f"The visible nested occurrence of {label} does not resolve uniquely")
        visible = matches[0]
        path.append(visible.Name)
    return root, definition, "".join(name + "." for name in path)


def _frame(root, prefix):
    return App.Placement(root.getSubObject(prefix, 4)) if prefix else App.Placement(root.Placement)


def _binding(links, operand, ref):
    root, _, prefix = _component_path(links, operand.component_path)
    inverse = _frame(root, prefix).inverse()

    def point(value):
        return list(inverse.multVec(App.Vector(*(coordinate * 1000 for coordinate in value)))) if value else None

    return {"root": root.Name, "sub": ref[1], "component_path": operand.component_path, "part": operand.part,
            "config_name": operand.config_name, "config_id": operand.config_id,
            "selector": operand.persistent.selector if operand.persistent else None,
            "geometry": operand.geometry, "datum": operand.datum,
            "point": point(operand.point_m), "axis": list(inverse.Rotation.multVec(App.Vector(*operand.axis))),
            "end": point(operand.end_m), "radius_m": operand.radius_m}


def _same_axis(left, right):
    return App.Vector(left).normalize().cross(right).Length <= _AXIS_TOL


def _faces(root, prefix, model, operand, point, axis, radius=None):
    matches = []
    for index in range(1, len(model.Shape.Faces) + 1):
        sub = f"{prefix}Face{index}"
        face = asmcore.element(root, sub)
        if face is None or face.ShapeType != "Face":
            continue
        surface = face.Surface
        if operand.geometry == "Cylinder":
            expected_radius = operand.radius_m if radius is None else radius
            if (surface.TypeId != "Part::GeomCylinder"
                    or abs(surface.Radius - 1000 * expected_radius) > _TOL_MM
                    or not _same_axis(surface.Axis, axis)
                    or (point - surface.Center).cross(axis).Length > _TOL_MM):
                continue
        elif (surface.TypeId != "Part::GeomPlane" or not _same_axis(surface.Axis, axis)
              or abs((point - surface.Position).dot(axis)) > _TOL_MM):
            continue
        matches.append((sub, face))
    if len(matches) <= 1:
        return [sub for sub, _ in matches]
    if operand.geometry == "Plane":
        vertex = Part.Vertex(point)
        return [sub for sub, face in matches if face.distToShape(vertex)[0] <= _TOL_MM]
    # Trim extrema can occur between seam vertices. Project the complete,
    # trimmed face onto the native cylinder axis before choosing a side.
    to_axis = App.Placement(point, App.Rotation(App.Vector(0, 0, 1), axis)).inverse()
    result = []
    for sub, face in matches:
        axial_face = face.copy(False, False)
        axial_face.Placement = to_axis.multiply(axial_face.Placement)
        bounds = axial_face.optimalBoundingBox(False, False)
        if bounds.isValid() and bounds.ZMin <= _TOL_MM and bounds.ZMax >= -_TOL_MM:
            result.append(sub)
    return result


def _edited_arm_radius(model, operand):
    """Match the one persistent concentric selector backed by the editable bore."""
    from . import native_ujoint_arm

    persistent = getattr(operand, "persistent", None)
    selector = persistent.selector if persistent else getattr(operand, "selector", None)
    if (selector != 2116603 or getattr(operand, "config_id", None) != 28
            or PureWindowsPath(operand.part).name.casefold() != "crank-arm.sldprt"
            or operand.component_path not in (("crank-arm<1>",), ["crank-arm<1>"])):
        return None
    try:
        native_ujoint_arm.inspect(Path(model.FwSourceFile).read_bytes())
        _, diameter = native_ujoint_arm.live_driver(model)
        return diameter / 2000
    except (AttributeError, OSError, ValueError):
        return None


def _edges(root, prefix, model, point, end):
    matches = []
    for index in range(1, len(model.Shape.Edges) + 1):
        sub = f"{prefix}Edge{index}"
        edge = asmcore.element(root, sub)
        if edge is None or edge.ShapeType != "Edge" or edge.Curve.TypeId not in (
                "Part::GeomLine", "Part::GeomLineSegment"):
            continue
        vertices = [vertex.Point for vertex in edge.Vertexes]
        if len(vertices) == 2 and any((a - point).Length <= _TOL_MM and (b - end).Length <= _TOL_MM
                                      for a, b in (vertices, vertices[::-1])):
            matches.append(sub)
    return matches


def reference(links, operand):
    """Find a uniquely matching datum, cylindrical face, planar face or edge."""
    root, leaf, prefix = _component_path(links, operand.component_path)
    model = leaf.LinkedObject
    owner = PureWindowsPath(getattr(model, "FwSourceFile", ""))
    if (owner.name.casefold() != PureWindowsPath(operand.part).name.casefold()
            or leaf.FwNativeConfiguration != operand.config_name):
        raise ValueError(f"Native mate operand owner changed on {leaf.Label}")
    point = App.Vector(*(coordinate * 1000 for coordinate in operand.point_m))
    axis = App.Vector(*operand.axis).normalize()
    if operand.datum is not None:
        _, name = _origin_plane(leaf, PLANES[operand.datum])
        sub = prefix + name
        datum = asmcore._datum_plane(root, sub)
        matches = [sub] if (datum is not None and _same_axis(datum[2], axis)
                            and abs((point - datum[1]).dot(axis)) <= _TOL_MM) else []
    elif operand.geometry == "Line":
        end = App.Vector(*(coordinate * 1000 for coordinate in operand.end_m))
        matches = _edges(root, prefix, model, point, end)
    else:
        matches = _faces(root, prefix, model, operand, point, axis)
        if not matches and operand.geometry == "Cylinder":
            radius = _edited_arm_radius(model, operand)
            if radius is not None:
                matches = _faces(root, prefix, model, operand, point, axis, radius=radius)
    if len(matches) != 1:
        raise ValueError(f"{operand.geometry.lower()} mate reference on {leaf.Label} has {len(matches)} matches")
    return root, matches[0]


def _restore_label(joint, label):
    if joint.Label == label:
        return
    # SOLIDWORKS mate names are scoped to the assembly. Preserve those names
    # across nested assemblies while retaining FreeCAD's usual label preference.
    with native_labels():
        joint.Label = label


def _orient_tangent(joint):
    from UtilsAssembly import getJcsGlobalPlc

    pairs = [(index, ref, asmcore._ref_geometry(ref[0], ref[1][0]))
             for index, ref in enumerate((joint.Reference1, joint.Reference2), 1)]
    side, plane, support = next(pair for pair in pairs if pair[2][0] == "plane")
    _, _, cylinder = next(pair for pair in pairs if pair[2][0] == "axis")
    world = getJcsGlobalPlc(getattr(joint, f"Placement{side}"), plane)
    outward = world.Rotation.multVec(App.Vector(0, 0, 1))
    if (cylinder[1] - support[1]).dot(outward) < 0:
        # FreeCAD's plane-cylinder joint applies the positive radius on the
        # connector's positive side. Keep the selected faces and orient the
        # connector toward the original cylinder instead of moving a part.
        prop = f"Offset{side}"
        offset = App.Placement(App.Vector(), App.Rotation(App.Vector(1, 0, 0), 180))
        with asmcore._no_creation_solve():
            setattr(joint, prop, getattr(joint, prop).multiply(offset))


def _resolve_binding(links, binding):
    root, _, prefix = _component_path(links, binding["component_path"])
    frame = _frame(root, prefix)
    operand = SimpleNamespace(**binding)
    point = binding["point"]
    if "grid" in binding:
        from .native_grid_assembly import bound_grid_point

        point = bound_grid_point(root, binding)
    operand.point_m = tuple(coord / 1000 for coord in frame.multVec(App.Vector(*point)))
    operand.axis = tuple(frame.Rotation.multVec(App.Vector(*binding["axis"])))
    operand.end_m = (tuple(coord / 1000 for coord in frame.multVec(App.Vector(*binding["end"])))
                     if binding["end"] is not None else None)
    return reference(links, operand)


def matches_original_reference(joint, ref):
    """Check a renumbered FreeCAD reference against its original native support."""
    if not ref or not ref[1]:
        return False
    try:
        binding, = [item for item in loads(getattr(joint, SUPPORT, "[]")) if item["root"] == ref[0].Name]
        links = asmcore.components(joint.Proxy.getAssembly(joint))
        component, name = _resolve_binding(links, binding)
        return component == ref[0] and all(item == name for item in ref[1])
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        return False


def is_derived_connector_for(joint, ref, side, body):
    """Check that a nested connector still follows the same native body and face."""
    if not ref or not ref[0] or getattr(joint, f"Detach{side}"):
        return False
    try:
        binding, = [item for item in loads(getattr(joint, SUPPORT, "[]")) if item["root"] == ref[0].Name]
        links = asmcore.components(joint.Proxy.getAssembly(joint))
        root, definition, _ = _component_path(links, binding["component_path"])
        if root != ref[0] or definition.LinkedObject != body:
            return False
        component, name = _resolve_binding(links, binding)
        if component != root or not ref[1] or not all(item == name for item in ref[1]):
            return False
        derived = joint.Proxy.findPlacement(joint, ref, side - 1)
        return derived.isSame(getattr(joint, f"Placement{side}"), 1e-7)
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        return False


def _grid_support(joint, prop):
    if prop != "Reference1":
        return [], None
    data = loads(getattr(joint, SUPPORT, "[]"))
    slots = [item for item in data if "grid" in item]
    return data, slots[0] if len(slots) == 1 else None


def follow_grid(joint, prop):
    """Follow a tracked pattern cell after its body changes, even if the index still exists."""
    data, binding = _grid_support(joint, prop)
    if binding is None:
        return None
    ref = getattr(joint, prop, None)
    if not ref or not ref[1] or ref[0].Name != binding["root"]:
        return False
    try:
        links = asmcore.components(joint.Proxy.getAssembly(joint))
        owner, name = _resolve_binding(links, binding)
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        return False
    if owner != ref[0]:
        return False
    changed = tuple(ref[1]) != (name, name)
    if changed:
        setattr(joint, prop, (owner, [name, name]))
    if binding["sub"] != name:
        binding["sub"] = name
        setattr(joint, SUPPORT, dumps(data, sort_keys=True))
    return changed


def detach_grid_pick(joint, prop):
    """An explicit connector change takes precedence over the imported cell."""
    data, binding = _grid_support(joint, prop)
    if binding is None:
        return
    ref = getattr(joint, prop, None)
    if ref and ref[1] and ref[0].Name == binding["root"]:
        links = asmcore.components(joint.Proxy.getAssembly(joint))
        try:
            owner, name = _resolve_binding(links, binding)
        except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
            return
        if owner == ref[0] and all(item == name for item in ref[1]):
            return
    binding.pop("grid")
    setattr(joint, SUPPORT, dumps(data, sort_keys=True))


def repair_lost(joint, prop):
    """Recover the original support. None means a tracked grid cell failed to resolve."""
    ref = getattr(joint, prop, None)
    if not ref or not ref[1] or not any(name.startswith("?") for name in ref[1]):
        return False
    links = asmcore.components(joint.Proxy.getAssembly(joint))
    sub = next(name[1:] for name in ref[1] if name.startswith("?"))
    try:
        binding, = [item for item in loads(getattr(joint, SUPPORT, "[]"))
                    if (item["root"], item["sub"]) == (ref[0].Name, sub)]
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    try:
        component, name = _resolve_binding(links, binding)
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        return None if "grid" in binding else False
    if component != ref[0]:
        return False
    setattr(joint, prop, (component, [name, name]))
    if sub != name:
        data = loads(getattr(joint, SUPPORT))
        for item in data:
            if (item["root"], item["sub"]) == (component.Name, sub):
                item["sub"] = name
        setattr(joint, SUPPORT, dumps(data, sort_keys=True))
    return True


def restore(assembly, links, rows, *, fixed=None):
    """Restore qualified physical mates without disturbing the saved component poses."""
    if fixed is not None:
        ground = set()
        for _, alias in fixed:
            stem, _, index = alias.rpartition("-")
            ground.add(_by_label(links, f"{stem}<{index}>"))
        for component in set(asmcore.grounded(assembly)) - ground:
            asmcore.float_(assembly, component)
        for component in ground:
            asmcore.fix(assembly, component)
    before = asmcore._save_placements(assembly)
    made, notes = 0, []
    members = asmcore.joint_group(assembly)
    for row in rows:
        start = set(members.Group)
        try:
            refs = [reference(links, operand) for operand in row.references]
            # The stock distance solver puts the planar face first. It
            # swaps references and frames but leaves the offsets in place.
            ordered = list(reversed(refs)) if row.kind == "Tangent" else refs
            value = None if row.value_si is None else row.value_si * 1000
            joint = asmcore.add_mate(assembly, row.kind, *ordered, value=value, name=row.name, preserve_pose=True)
            if row.kind == "Tangent":
                _orient_tangent(joint)
            _restore_label(joint, row.name)
            stored = [(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2)]
            if joint.Label != row.name or stored != ordered or (not row.suppressed and not asmcore.satisfied(joint)):
                raise ValueError("The references do not satisfy this mate at their saved placements")
            for name, val in (("FwNativeMateId", row.native_id), ("FwNativeMateAlignment", row.alignment)):
                joint.addProperty("App::PropertyInteger", name, "Source file")
                setattr(joint, name, val)
                joint.setEditorMode(name, 1)
            joint.addProperty("App::PropertyString", SUPPORT, "Source file")
            setattr(joint, SUPPORT, dumps([_binding(links, operand, ref)
                                           for operand, ref in zip(row.references, refs, strict=True)], sort_keys=True))
            joint.setEditorMode(SUPPORT, 2)
            if row.suppressed:
                joint.addProperty("App::PropertyBool", "FwUserSuppressed", "FreeCAD")
                joint.FwUserSuppressed = joint.Suppressed = True
            made += 1
        except (AttributeError, KeyError, RuntimeError, ValueError) as error:
            for joint in set(members.Group) - start:
                assembly.Document.removeObject(joint.Name)
            notes.append(f"{row.name}: {error}")
        finally:
            asmcore._restore_placements(assembly, before)
    assembly.Document.recompute()
    if made:
        from swstyle import asmpersist
        asmpersist.install()
        asmpersist.keep(assembly)
    return made, notes
