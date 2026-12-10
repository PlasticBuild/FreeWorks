# SPDX-License-Identifier: LGPL-2.1-or-later
"""Create a two-cylinder assembly and its physical native mates from a live FreeCAD document."""

from functools import lru_cache
from math import isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack

from . import native_concentric_mates, native_mates, native_mixed_mate_part_authoring as part_author
from .native_complex_assembly_records import MATES, TREE, XML_POSE_FIXED, bindings, codecs, require, wide
from .native_mixed_mate_author_envelope import ASSEMBLY_CREATED, ASSEMBLY_STAMP, TRANSFORM_STAMP, make_non_mate_streams
from .native_mixed_mate_author_fields import MATE_RECORDS
from .native_mixed_mate_records import decode, read_bundle


@lru_cache(maxsize=1)
def _index_writer():
    runtime = Path(__file__).resolve().with_name("native_trial")
    return run_path(str(runtime / "cylinder_core/assembly-native-core/linked-xml/encode-linked-xml.py"))


def _encode_mates(assembly, fixed, moving, distance, labels):
    paths = [PureWindowsPath(part.leaf) for part in (fixed, moving)]
    instances = [part.stem + "-1@" + assembly.stem for part in paths]
    words = {
        "concentric": labels[0], "distance_name": labels[1], "configuration": "Default", "dimension_name": "D1",
        "fixed_instance": instances[0], "moving_instance": instances[1],
        "fixed_plane": "Front Plane@" + instances[0], "moving_plane": "Front Plane@" + instances[1],
        "fixed_path": str(paths[0]), "moving_path": str(paths[1]),
        "fixed_stem": paths[0].stem, "moving_stem": paths[1].stem,
        "distance": distance, "negative_distance": -distance, "moving_top": distance + moving.depth_mm / 1000,
        "fixed_height": fixed.depth_mm / 1000, "moving_height": moving.depth_mm / 1000,
        "fixed_radius": fixed.radius_mm / 1000, "moving_radius": moving.radius_mm / 1000,
        "fixed_creation": fixed.created, "moving_creation": moving.created,
        "fixed_producer": fixed.producer[0], "moving_producer": moving.producer[0],
        "fixed_epoch": fixed.producer[1], "moving_epoch": moving.producer[1],
        "fixed_selector": 683, "moving_selector": 856,
        "assembly_stamp": ASSEMBLY_STAMP, "fixed_stamp": fixed.model_revision + 14,
        "moving_stamp": moving.model_revision + 14,
    }
    payload = bytearray()
    for _section, fields in MATE_RECORDS:
        for field in fields:
            if isinstance(field, int):
                payload.extend(bytes(field))
            elif isinstance(field, str):
                payload.extend(bytes.fromhex(field))
            else:
                kind, value = field
                if kind == "class":
                    declaration = value.encode("ascii")
                    payload.extend(pack("<3H", 0xffff, 1, len(declaration)) + declaration)
                elif kind == "text":
                    payload.extend(wide(words[value]))
                else:
                    payload.extend(pack({"real": "<d", "integer": "<I"}[kind], words[value]))
    verified = decode(payload)
    require(verified is not None and verified.distance.value_m == distance
            and (verified.concentric.name, verified.distance.name) == labels
            and tuple(ref.producer for ref in verified.concentric.references) == (fixed.producer, moving.producer),
            "The generated native mates failed their typed readback")
    return bytes(payload)


def _component_index(assembly, parts, distance):
    writer = _index_writer()
    fixed, moving = parts
    moved = (*XML_POSE_FIXED[:14], distance, XML_POSE_FIXED[15])
    # The assembly stores the resolved component stamp, 14 above the part's model stamp.
    components = tuple(writer["Component"](PureWindowsPath(part.leaf), index, 24 + index, part.radius_mm / 1000,
                                          part.depth_mm / 1000, part.model_revision + 14, TRANSFORM_STAMP, pose)
                       for index, (part, pose) in enumerate(zip(parts, (XML_POSE_FIXED, moved), strict=True)))
    radius = max(fixed.radius_mm, moving.radius_mm) / 1000
    top = max(fixed.depth_mm / 1000, distance + moving.depth_mm / 1000)
    return writer["build_component_tree"](assembly, components, (-radius, -radius, 0., radius, radius, top), ASSEMBLY_STAMP,
                                          assembly_created=ASSEMBLY_CREATED,
                                          part_creations=tuple(part.created for part in parts))


def build(leaf, fixed_bytes, moving_bytes, distance, labels):
    """Build one native .SLDASM from constructed part identities and mate dimensions."""
    assembly = PureWindowsPath(leaf)
    parts = tuple(part_author.inspect(data) for data in (fixed_bytes, moving_bytes))
    fixed, moving = parts
    require(assembly.name == leaf and assembly.suffix.casefold() == ".sldasm"
            and fixed.leaf.casefold() != moving.leaf.casefold(), "Use one assembly and two distinct part filenames")
    require(all(isfinite(value) and 5. <= value <= 25. for value in (fixed.radius_mm, moving.radius_mm))
            and all(isfinite(value) and 10. <= value <= 35. for value in (fixed.depth_mm, moving.depth_mm))
            and isfinite(distance) and .020 <= distance <= .040
            and fixed.depth_mm < distance * 1000 + moving.depth_mm,
            "Use coaxial cylinders within the supported radius, Pad depth and axial Distance ranges")
    require(len(set(labels)) == 2 and all(0 < len(label) <= 80 and label.isascii() and label.isprintable()
                                         for label in labels), "Use two distinct printable native mate names")
    streams = make_non_mate_streams(assembly, PureWindowsPath(fixed.leaf), PureWindowsPath(moving.leaf),
                                    distance, moving.depth_mm / 1000, parts, labels=labels)
    streams[MATES] = _encode_mates(assembly, fixed, moving, distance, labels)
    streams[TREE] = _component_index(assembly, parts, distance)
    bindings(streams[TREE])
    codec, make_archive = codecs()
    result = make_archive(streams)
    require({name: row.expanded for name, row in codec["parse_archive"](result).streams.items()} == streams,
            "The generated native assembly failed its archive readback")
    return result


def matches(doc):
    from swstyle import asmcore

    asm = asmcore.assembly_of(doc)
    if asm is None or doc.Meta.get("FreeWorksSourceKind"):
        return False
    joints = next((item for item in asm.Group if item.TypeId == "Assembly::JointGroup"), None)
    if joints is None:
        return False
    actual = {asmcore.mate_type(item) for item in joints.Group if not hasattr(item, "ObjectToGround")}
    return actual == {"Concentric", "Distance"}


def write(doc, target, published):
    import FreeCAD as App
    from swstyle import asmcore

    from .assembly import read_tree
    from .native_export import _cylinder_dimensions, _same_solid

    asm = asmcore.assembly_of(doc)
    components = asmcore.components(asm)
    group = asmcore.joint_group(asm)
    ground, = (item for item in group.Group if hasattr(item, "ObjectToGround"))
    fixed = ground.ObjectToGround
    require(asm.Placement.isIdentity() and not asm.ExpressionEngine and len(components) == 2 and fixed in components
            and len(group.Group) == 3 and fixed.Placement.isIdentity(),
            "Use two directly linked cylinders with the first grounded at the assembly origin")
    moving, = (link for link in components if link != fixed)
    bodies = []
    dimensions = []
    leaves = []
    for link in (fixed, moving):
        body = link.LinkedObject
        require(link.TypeId == "App::Link" and body is not None and body.TypeId == "PartDesign::Body"
                and body.Document == doc and not getattr(body, "FwSourceFile", "") and body.Placement.isIdentity()
                and link.ScaleVector == App.Vector(1, 1, 1) and not link.ExpressionEngine and link.Visibility,
                "Use two visible unscaled local editable cylinders")
        leaves.append(body.Label + ".SLDPRT")
        dimensions.append(_cylinder_dimensions(body))
        bodies.append(body)
    require(bodies[0] != bodies[1], "Use two different editable parts")
    joints = {asmcore.mate_type(item): item for item in group.Group if item != ground}
    distance_mm = abs(joints["Distance"].Distance.Value)
    require(moving.Placement.Rotation.isSame(App.Rotation(), 1e-7)
            and (moving.Placement.Base - App.Vector(0, 0, distance_mm)).Length < 1e-7,
            "Solve the axial Distance at the original coaxial alignment before saving")
    cylinder_refs = set()
    for link, (radius, depth) in zip((fixed, moving), dimensions, strict=True):
        probe = native_concentric_mates.CylinderReference("", "", PureWindowsPath(), 0, "", (0, 0), 0,
                                                          (0., 0., (link.Placement.Base.z + depth) / 1000),
                                                          (0., 0., -1.), radius / 1000)
        cylinder_refs.add(native_concentric_mates._cylinder_face(link, probe))
    plane_refs = {native_mates._origin_plane(link, native_mates.PLANES["Front Plane"]) for link in (fixed, moving)}
    for kind, expected in (("Concentric", cylinder_refs), ("Distance", plane_refs)):
        joint = joints[kind]
        actual = {(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2) if ref[1]}
        require(actual == expected and asmcore.satisfied(joint) and not joint.ExpressionEngine
                and joint.Offset1.isIdentity() and joint.Offset2.isIdentity(),
                f"Use the solved {kind} mate on its physical reference pair")
    require(not getattr(joints["Concentric"], asmcore.LOCK_PROP), "Leave the coaxial rotation unlocked")
    parts = [part_author.build(leaf, *size) for leaf, size in zip(leaves, dimensions, strict=True)]
    labels = (joints["Concentric"].Label, joints["Distance"].Label)
    payload = build(published.name, *parts, distance_mm / 1000, labels)
    for leaf, data, body in zip(leaves, parts, bodies, strict=True):
        sidecar = target.with_name(leaf)
        sidecar.write_bytes(data)
        require(_same_solid(body, sidecar), "The authored native part does not match its editable cylinder")
    target.write_bytes(payload)
    root = read_tree(str(target))
    instances = [(comp, pose) for comp, pose in root.walk() if comp.doc_type == "PART"]
    verified, resolved = read_bundle(target, root, instances)
    require(verified is not None and len(resolved) == 2 and verified.distance.value_m == distance_mm / 1000,
            "The authored assembly failed its native mate and part binding checks")
