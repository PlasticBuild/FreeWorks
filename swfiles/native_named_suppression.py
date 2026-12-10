# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the measured configuration-scoped mover state and exact sidecars."""

from hashlib import sha256
from math import degrees, isclose
from pathlib import Path

from . import assembly as adapter, native_mates, native_named_assembly, native_named_suppression_records
from .native_named_configuration_records import decode_assembly, require, source_bytes
from .sldtree.container import read_streams
from .sw2fc import assembly as native_tree


def _layout(source, raw, doc):
    require(sha256(raw).hexdigest() == doc.Meta.get(native_named_assembly.SOURCE_PIN),
            "The source assembly changed after Open")
    return decode_assembly(source, read_streams(raw)[1])


def _validate_link(link, data, source):
    """Preserve the selected editable cylinder and its original assembly placement."""
    require(link.FwNativePartConfiguration == data["configuration_name"]
            and link.LinkedObject.TypeId == "PartDesign::Body",
            "The linked part configuration changed")
    body = link.LinkedObject
    operations = [item for item in body.Group if item.TypeId not in ("PartDesign::Plane", "PartDesign::Line")]
    require([item.TypeId for item in operations] == ["Sketcher::SketchObject", "PartDesign::Pad"]
            and operations[-1] == body.Tip, "The linked part feature tree changed")
    sketch, pad = operations
    require([sketch.Label, pad.Label] == body.FwNativeLocalFeatureLabels
            and sketch.GeometryCount == 1 and sketch.ConstraintCount == 1 and sketch.getDriving(0)
            and sketch.Constraints[0].Type == "Radius" and pad.Profile[0] == sketch
            and isclose(sketch.getDatum(0).Value, data["radius_mm"], rel_tol=0, abs_tol=1e-7)
            and isclose(pad.Length.Value, data["pad_mm"], rel_tol=0, abs_tol=1e-7)
            and not any(obj.ExpressionEngine for obj in (body, sketch, pad)),
            "The original driving Sketch and Pad are required")
    pose = adapter._placement(native_tree.parse_transform(" ".join(map(str, data["transform"]))))
    require((link.Placement.Base - pose.Base).Length < 1e-7
            and link.Placement.Rotation.isSame(pose.Rotation, 1e-7), "The occurrence placement changed")
    _, exact, _ = native_named_assembly.exact_configured_body(source, data)
    shape = body.Shape
    require(shape.isValid() and len(shape.Solids) == 1 and len(shape.Faces) == len(exact.Faces)
            and shape.cut(exact).Volume + exact.cut(shape).Volume < 1e-8,
            "A linked part was edited. Save the changed part separately before editing this suppression state")


def _live_suppression(doc, source, selected):
    from swstyle import asmcomp, asmcore

    assembly = asmcore.assembly_of(doc)
    require(assembly is not None and assembly.FwNativeActiveConfiguration == selected["name"],
            "Open the saved active assembly configuration to edit occurrence suppression")
    links = asmcore.components(assembly)
    by_id = {getattr(link, "FwNativeOccurrenceId", None): link for link in links}
    require(len(links) == len(by_id) == 2 and by_id.keys() == selected["components"].keys(),
            "Keep the two original native component occurrences")
    fixed, moving = by_id[24], by_id[25]
    require(not asmcomp.is_suppressed(fixed) and fixed.Visibility, "The original grounded component must remain visible")
    bodies = [link.LinkedObject for link in links]
    owned = {assembly, *links, *bodies}
    owned.update(item for body in bodies for item in body.Group)
    for container in (assembly, *bodies):
        origin = container.Origin
        if origin is not None:
            owned.add(origin)
            owned.update(origin.OriginFeatures)
    require(not any(item not in owned and (item.isDerivedFrom("Part::Feature") or item.TypeId == "App::Link")
                    for item in doc.Objects), "There is other geometry outside the measured assembly occurrences")
    for identity, data in selected["components"].items():
        _validate_link(by_id[identity], data, source.with_name(data["file"]))
    suppressed = asmcomp.is_suppressed(moving)
    require(suppressed or moving.Visibility, "Use component suppression to make this edit")
    group = asmcore.joint_group(assembly)
    grounded = [joint for joint in group.Group if hasattr(joint, "ObjectToGround")]
    require(len(group.Group) == 3 and len(grounded) == 1 and grounded[0].ObjectToGround == fixed,
            "The original ground and mate structure is required")
    mates = {joint.Label: joint for joint in asmcore.mates(assembly)}
    require(mates.keys() == selected["mate_ids"].keys(), "The native mate identities changed")
    components = {f"{Path(row['file']).stem}-1": by_id[identity] for identity, row in selected["components"].items()}
    for row in (native_mates.PlaneMate(**entry) for entry in selected["mates"]):
        joint = mates[row.name]
        expected = {native_mates._origin_plane(components[name], native_mates.PLANES[row.plane])
                    for name in row.components}
        require(joint.FwNativeMateId == selected["mate_ids"][row.name]
                and asmcore.mate_type(joint) == row.kind and bool(joint.Suppressed) == suppressed
                and {(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2)} == expected,
                f"The mate {row.name} no longer matches the native occurrence references")
        if row.kind == "Angle":
            require(isclose(joint.Angle.Value, degrees(row.value_si), rel_tol=0, abs_tol=1e-7),
                    "The driving native mate angle changed")
    return suppressed


def write(doc, source, staged):
    """Prepare one assembly and its original sidecars in the existing Save As staging folder."""
    raw = source_bytes(source)
    original = _layout(source, raw, doc)
    selected = original["configurations"][original["as_saved_active"]]
    require(selected["name"] == "LongMover", "This native suppression edit uses the LongMover configuration")
    was_suppressed = selected["components"][25]["suppressed"]
    suppressed = _live_suppression(doc, source, selected)

    # Read each original sidecar once for publishing, after the live checks.
    sidecars = {}
    for leaf, part in original["sidecars"].items():
        payload = source_bytes(source.with_name(leaf))
        require(sha256(payload).hexdigest() == part["source_pin"]
                == doc.Meta.get(native_named_assembly.sidecar_pin_key(leaf)),
                f"The linked part changed after Open: {leaf}")
        sidecars[leaf] = payload
    if suppressed == was_suppressed:
        data = raw
    elif suppressed:
        data = native_named_suppression_records.suppress(raw)
    else:
        mover = selected["components"][25]["file"]
        fixed = selected["components"][24]["file"]
        data = native_named_suppression_records.resolve(raw, sidecars[mover], sidecars[fixed])
    for leaf, payload in sidecars.items():
        with staged.with_name(leaf).open("xb") as file:
            file.write(payload)
    with staged.open("xb") as file:
        file.write(data)
    recovered = native_named_assembly.measured_layout(staged)
    require(recovered is not None and recovered["as_saved_active"] == original["as_saved_active"]
            and recovered["configurations"][0] == original["configurations"][0]
            and recovered["configurations"][1]["components"][25]["suppressed"] == suppressed
            and recovered["configurations"][1]["mate_ids"] == original["configurations"][1]["mate_ids"]
            and recovered["sidecars"] == original["sidecars"],
            "The staged assembly did not preserve the expected native configurations and part files")
