# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve a verified native nested assembly while authoring its edited linked part."""

from hashlib import file_digest
import json
from math import degrees, isclose
from pathlib import Path
from shutil import copyfile
from struct import error as StructError
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError

from . import native_mates
from .native_nested_records import IDENTITY, discover, matches

MARKER = "FreeWorksNestedMovingSource"


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _digest(path):
    with path.open("rb") as source:
        return file_digest(source,"sha256").hexdigest()


def _same_pose(obj, pose=IDENTITY):
    from .assembly import _placement

    matrix = [[pose[column*4+row] for column in range(4)] for row in range(4)]
    expected = _placement(matrix)
    return ((obj.Placement.Base-expected.Base).Length<1e-7
            and obj.Placement.Rotation.isSame(expected.Rotation,1e-8))


def _link_source(link):
    body = link.LinkedObject
    _require(body is not None and body.TypeId=="PartDesign::Body" and body.FwSourceFile,
             "Expected an editable linked body from the original native package")
    return Path(body.FwSourceFile).resolve()


def _components(top, bundle, *, check_moving_pose=True, part_paths=None):
    from swstyle import asmcore

    _require(top is not None and _same_pose(top),"Keep the main assembly at the original frame")
    direct = asmcore.components(top)
    _require(len(direct)==2 and {item.TypeId for item in direct}=={"App::Link","Assembly::AssemblyLink"},
             "Expected the original direct part and one subassembly")
    part, = [item for item in direct if item.TypeId=="App::Link"]
    nested, = [item for item in direct if item.TypeId=="Assembly::AssemblyLink"]
    inner = nested.LinkedObject
    fixed_path, moving_path = part_paths or (bundle.source.with_name(bundle.fixed.leaf),
                                             bundle.source.with_name(bundle.moving.leaf))
    _require(_link_source(part)==fixed_path
             and inner is not None and inner.TypeId=="Assembly::AssemblyObject"
             and nested.Rigid and _same_pose(nested,bundle.nested.pose) and _same_pose(inner),
             "Keep the original rigid subassembly at its native placement")
    children = asmcore.components(inner)
    _require(len(children)==2 and all(item.TypeId=="App::Link" for item in children),
             "Expected two editable child part links in the original nested assembly")
    by_file = {_link_source(item): item for item in children}
    _require(set(by_file)=={fixed_path,moving_path} and by_file[fixed_path].LinkedObject==part.LinkedObject,
             "Keep the shared fixed part and exact moving child")
    fixed, moving = by_file[fixed_path], by_file[moving_path]
    _require(_same_pose(part,bundle.direct.pose) and _same_pose(fixed,bundle.fixed.pose)
             and (not check_moving_pose or _same_pose(moving,bundle.moving.pose))
             and all(row.FwNativeConfiguration=="Default" and row.Visibility and not row.ExpressionEngine
                     for row in (part,nested,fixed,moving)),
             "Keep the original native occurrence poses and configuration bindings")
    return part, inner, fixed, moving


def _mate_names(bundle,fixed,moving):
    return {bundle.fixed.alias:fixed, bundle.moving.alias:moving}


def restore(doc, top, path):
    """Restore both native child mates when the native package verifies."""
    from .native_export import _cylinder_dimensions, _same_solid
    from swstyle import asmcore

    try:
        bundle = discover(Path(path).resolve())
        _direct, inner, fixed, moving = _components(top,bundle)
        _require(matches(_cylinder_dimensions(fixed.LinkedObject),bundle.fixed_dimensions,1e-9)
                 and matches(_cylinder_dimensions(moving.LinkedObject),bundle.moving_dimensions,1e-9)
                 and _same_solid(fixed.LinkedObject,bundle.source.with_name(bundle.fixed.leaf))
                 and _same_solid(moving.LinkedObject,bundle.source.with_name(bundle.moving.leaf)),
                 "The linked part histories and native solids disagree")
    except (AttributeError, KeyError, OSError, ValueError, StructError, ParseError):
        return
    grounding = asmcore.fix(inner,fixed)
    try:
        native_mates.make_plane_mates(inner,_mate_names(bundle,fixed,moving),bundle.mates)
    except Exception:
        doc.removeObject(grounding.Name)
        doc.recompute()
        return
    doc.Meta = {**dict(doc.Meta), MARKER:json.dumps(bundle.pins,sort_keys=True)}
    doc.recompute()


def _check_mates(top, direct, inner, fixed, moving, bundle, *, native_ids=None):
    from swstyle import asmcore

    _require(list(asmcore.grounded(top))==[direct] and list(asmcore.grounded(inner))==[fixed],
             "Keep the original fixed component in each assembly")
    _require(len(asmcore.joint_group(top).Group)==1,"Keep the original grounded carrier")
    joints = {joint.Label:joint for joint in asmcore.joint_group(inner).Group
              if joint not in asmcore.grounded(inner).values()}
    _require(len(joints)==2 and set(joints)=={row.name for row in bundle.mates},"Keep both native child mates")
    links = _mate_names(bundle,fixed,moving)
    angle = None
    for row in bundle.mates:
        joint = joints[row.name]
        if native_ids is not None:
            _require(joint.FwNativeMateId == native_ids[row.name], "Keep the original native child mate identity")
        expected = {native_mates._origin_plane(links[component],native_mates.PLANES[row.plane])
                    for component in row.components}
        actual = {(ref[0],ref[1][0]) for ref in (joint.Reference1,joint.Reference2)}
        _require(actual==expected and asmcore.mate_type(joint)==row.kind and asmcore.satisfied(joint),
                 "Keep the native mate references and solved geometry")
        if row.kind=="Angle":
            angle = joint.Angle.Value
    _require(angle is not None, "Keep the driving child angle mate")
    return angle


def _use_relative_paths(package, assembly_names):
    from .native_nested_portability import UnsupportedPortability, rewrite_assembly

    try:
        original = {name: (package / name).read_bytes() for name in assembly_names}
        relative = {name: rewrite_assembly(data, name) for name, data in original.items()}
    except UnsupportedPortability:
        return False
    for name, data in relative.items():
        if data != original[name]:
            (package / name).write_bytes(data)
    return relative != original


def write(doc,target,dimensions,same_solid,author_cylinder):
    from swstyle import asmcore
    from .native_nested_pose_records import pose_at, write_bundle_assemblies

    bundle = discover(Path(doc.Meta["FreeWorksSource"]).resolve())
    _require(target.name==bundle.source.name and target.parent.parent.is_dir() and not target.parent.exists(),
             f"Use {bundle.source.name} in a new bundle folder")
    stamp = doc.Meta.get(MARKER)
    _require(stamp in {json.dumps(bundle.pins,sort_keys=True),bundle.pins[bundle.moving.leaf]},
             "The tracked native bundle changed on disk")
    top = asmcore.assembly_of(doc)
    direct,inner,fixed,moving = _components(top,bundle,check_moving_pose=False)
    angle = _check_mates(top,direct,inner,fixed,moving,bundle)
    old_angle, = [degrees(mate.value_si) for mate in bundle.mates if mate.kind == "Angle"]
    moved = not isclose(old_angle,angle,rel_tol=0,abs_tol=1e-9)
    expected_pose = pose_at(angle,.025) if moved else bundle.moving.pose
    _require(_same_pose(moving,expected_pose),
             "Solve the child angle at the original 25 mm component offset before saving")
    _require(matches(dimensions(fixed.LinkedObject),bundle.fixed_dimensions,1e-9)
             and same_solid(fixed.LinkedObject,bundle.source.with_name(bundle.fixed.leaf)),
             "Keep the fixed linked cylinder unchanged")
    radius,depth = dimensions(moving.LinkedObject)
    _require(isclose(radius,bundle.moving_dimensions[0],rel_tol=0,abs_tol=1e-9) and 10<=depth<=35,
             "Keep the moving cylinder radius and set its Pad depth between 10 and 35 mm")
    depth_changed = not isclose(depth,bundle.moving_dimensions[1],rel_tol=0,abs_tol=1e-9)
    with TemporaryDirectory(prefix="fw-nested-assembly-",dir=target.parent.parent) as temporary:
        package = Path(temporary)/"bundle"
        package.mkdir()
        for name,digest in bundle.pins.items():
            if (depth_changed and name==bundle.moving.leaf
                    or moved and name in (bundle.source.name,bundle.nested.leaf)):
                continue
            copyfile(bundle.source.with_name(name),package/name)
            _require(_digest(package/name)==digest,"The original native assembly member changed during Save As")
        if depth_changed:
            author_cylinder(moving.LinkedObject,package/bundle.moving.leaf)
        if moved:
            write_bundle_assemblies(bundle,package,angle,depth)
        relocated = _use_relative_paths(package, (bundle.source.name, bundle.nested.leaf))
        if moved or relocated:
            readback = discover(package/target.name)
            written_angle, = [degrees(mate.value_si) for mate in readback.mates if mate.kind == "Angle"]
            _require(isclose(written_angle,angle,rel_tol=0,abs_tol=1e-9)
                     and matches(readback.moving.pose,expected_pose)
                     and matches(readback.moving_dimensions,(radius,depth),1e-9)
                     and readback.pins[bundle.fixed.leaf]==bundle.pins[bundle.fixed.leaf],
                     "The complete native nested bundle failed readback")
        _require(not target.parent.exists(),"The new native bundle folder was created during Save As")
        package.rename(target.parent)
