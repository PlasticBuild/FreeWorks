# SPDX-License-Identifier: LGPL-2.1-or-later
"""Open and save two editable cylinders with native concentric and distance mates."""

from dataclasses import replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from . import native_concentric_mates, native_mates
from .native_complex_assembly_records import near, require


MARKER = "FreeWorksNativeMixedMateAssembly"


def _digest(data):
    return sha256(data).hexdigest()


def _part_path(link, assembly_path, ref):
    path = Path(link.LinkedObject.FwSourceFile).resolve(strict=True)
    require(path.parent == assembly_path.parent and path.name.casefold() == ref.part.name.casefold(),
            "Expected the native mate's adjacent editable part")
    return path


def restore(doc, asm, path, links, layout):
    """Reconstruct both native joints at their stored position as one operation."""
    import FreeCAD as App
    from swstyle import asmcore

    from .mates import _restore
    from .native_export import _cylinder_dimensions

    source = Path(path).resolve(strict=True)
    members = {}
    for ref in layout.concentric.references:
        link = links[ref.component]
        body = link.LinkedObject
        _cylinder_dimensions(body)
        pad = body.Tip
        pad.Profile[0].Label = "Sketch1"
        pad.Label = ref.producer_name
        members[ref.component] = _digest(_part_path(link, source, ref).read_bytes())
    group = asmcore.joint_group(asm)
    existing = set(group.Group)
    before = {link: App.Placement(link.Placement) for link in links.values()}
    try:
        made = native_concentric_mates.make(asm, links, layout.concentric)
        made += native_mates.make_plane_mates(asm, links, (layout.distance,))
        require(made == 2, "The native concentric and axial distance mates must both solve")
        identities = {layout.concentric.name: layout.concentric.native_id, layout.distance.name: layout.distance_id}
        for joint in set(group.Group) - existing:
            joint.addProperty("App::PropertyInteger", "FwNativeMateId", "Source file", "Native mate identity")
            joint.FwNativeMateId = identities[joint.Label]
            joint.setEditorMode("FwNativeMateId", 1)
    except Exception:
        for joint in set(group.Group) - existing:
            doc.removeObject(joint.Name)
        _restore(asm, before)
        raise
    doc.Meta = {**doc.Meta, MARKER: json.dumps({"assembly": _digest(source.read_bytes()), "parts": members},
                                               sort_keys=True)}
    return made


def _links(asm, layout):
    from swstyle import asmcore

    def label(instance):
        component, _, occurrence = instance.rpartition("-")
        return f"{component}<{occurrence}>"

    labels = {label(ref.component): ref for ref in layout.concentric.references}
    components = asmcore.components(asm)
    require(len(components) == 2 and {link.Label for link in components} == labels.keys(),
            "Keep both original native component instances")
    return {labels[link.Label].component: link for link in components}


def _check_joints(asm, links, layout, fixed, moving, moving_height_m):
    from swstyle import asmcore

    group = asmcore.joint_group(asm)
    ground, = (joint for joint in group.Group if hasattr(joint, "ObjectToGround"))
    joints = {joint.Label: joint for joint in group.Group if joint != ground}
    require(ground.ObjectToGround == fixed and len(group.Group) == 3
            and joints.keys() == {layout.concentric.name, layout.distance.name},
            "Keep the original grounded component and the two native mates")
    distance = abs(joints[layout.distance.name].Distance.Value)
    delta = distance / 1000 - layout.distance.value_m + moving_height_m - layout.heights_m[1]
    cylinder = set()
    for ref in layout.concentric.references:
        link = links[ref.component]
        if link == moving:
            x, y, z = ref.point
            ref = replace(ref, point=(x, y, z + delta))
        cylinder.add(native_concentric_mates._cylinder_face(link, ref))
    planes = {native_mates._origin_plane(links[name], native_mates.PLANES[layout.distance.plane])
              for name in layout.distance.components}
    for name, kind, identity, native in ((layout.concentric.name, "Concentric", layout.concentric.native_id, cylinder),
                                         (layout.distance.name, "Distance", layout.distance_id, planes)):
        joint = joints[name]
        actual = {(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2) if ref[1]}
        require(asmcore.mate_type(joint) == kind and joint.FwNativeMateId == identity
                and actual == native and not joint.ExpressionEngine
                and joint.Offset1.isIdentity() and joint.Offset2.isIdentity() and asmcore.satisfied(joint),
                f"Keep the solved {kind} mate on its original references")
    require(not getattr(joints[layout.concentric.name], asmcore.LOCK_PROP),
            "Keep the original unlocked concentric rotation")
    return distance


def write(doc, target, published):
    import FreeCAD as App
    from swstyle import asmcore

    from . import native_mixed_mate_records as records
    from .native_export import _cylinder_dimensions, _same_solid
    from .native_mixed_mate_write_records import rewrite
    from .sldtree.container import read_streams

    source = Path(doc.Meta["FreeWorksSource"]).resolve(strict=True)
    require(published is not None and published.name.casefold() == source.name.casefold()
            and published.parent.resolve() != source.parent,
            "Save the mixed-mate assembly under its native name in a new folder")
    pins = json.loads(doc.Meta[MARKER])
    original = source.read_bytes()
    require(pins["assembly"] == _digest(original), "The native assembly changed after Open")
    _, streams = read_streams(original)
    layout = records.decode(streams.get(native_mates.MATES_STREAM, b""))
    require(layout is not None, "Expected the original native concentric and axial distance mates")
    asm = asmcore.assembly_of(doc)
    require(asm is not None and asm.Placement.isIdentity() and not asm.ExpressionEngine,
            "Keep the assembly at the document origin")
    links = _links(asm, layout)
    fixed, moving = (links[name] for name in layout.distance.components)
    inputs = {}
    moving_height = layout.heights_m[1]
    changed_part = None
    for ref in layout.concentric.references:
        link = links[ref.component]
        body = link.LinkedObject
        part = _part_path(link, source, ref)
        payload = part.read_bytes()
        radius, height = _cylinder_dimensions(body)
        require(near(radius / 1000, ref.radius) and pins["parts"][ref.component] == _digest(payload)
                and body.Placement.isIdentity() and link.ScaleVector == App.Vector(1, 1, 1)
                and not link.ExpressionEngine and link.Visibility,
                "Keep the original component axes, sources and visibility")
        if link == moving and not near(height / 1000, layout.heights_m[1]):
            require(isfinite(height) and height > 0., "Expected a positive finite moving Pad depth")
            moving_height = height / 1000
            changed_part = part, ref
        else:
            require(_same_solid(body, part), "Keep the fixed part and any unedited Pad geometry")
        inputs[part] = payload
    distance = _check_joints(asm, links, layout, fixed, moving, moving_height)
    require(isfinite(distance) and distance > 0. and fixed.Placement.isIdentity()
            and moving.Placement.Rotation.isSame(App.Rotation(), 1e-7)
            and (moving.Placement.Base - App.Vector(0, 0, distance)).Length < 1e-7,
            "The solved moving component must stay coaxial at the driving distance")
    parts = dict(inputs)
    if changed_part is not None:
        from .native_mixed_mate_pad import rewrite as rewrite_pad

        moving_source, moving_ref = changed_part
        parts[moving_source] = rewrite_pad(inputs[moving_source], layout.heights_m[1] * 1000, moving_height * 1000)
    output = rewrite(original, published.name, distance / 1000, moving_height_m=moving_height)
    require(source.read_bytes() == original and all(part.read_bytes() == payload for part, payload in inputs.items()),
            "The assembly or its linked parts changed during Save As")
    for part, payload in parts.items():
        target.with_name(part.name).write_bytes(payload)
    if changed_part is not None:
        revised = target.with_name(moving_source.name)
        records._part_dimensions(revised, moving_ref, moving_height)
        require(_same_solid(moving.LinkedObject, revised), "The native moving Pad differs from the edited body")
    target.write_bytes(output)
