# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve a linked native angle-mate assembly and its editable composed component."""

from hashlib import file_digest
import json
from math import degrees as angle_degrees, isclose
from pathlib import Path
from shutil import copyfile
from struct import error as StructError
from xml.etree.ElementTree import ParseError

import FreeCAD as App

from . import native_composed_body, native_mates, part
from .body_transform import matches_body_set


MARKER = "FreeWorksComplexLinkedAssemblyState"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def source_part(body, directory):
    value = getattr(body, "FwSourceFile", "")
    require(body.TypeId == "PartDesign::Body" and value, "Expected an editable native linked component")
    source = Path(value).resolve()
    require(source.parent == directory and source.suffix.casefold() == ".sldprt" and source.is_file(),
            "Expected the original adjacent native component")
    return source


def bundle(doc, source):
    from swstyle import asmcore
    from .native_export import _cylinder_dimensions, _linked_planar_assembly, _same_solid

    assembly = asmcore.assembly_of(doc)
    require(assembly is not None and assembly.Placement.isIdentity() and not assembly.ExpressionEngine,
            "Keep the original linked assembly at the document origin")
    fixed, mover, placement, mates = _linked_planar_assembly(doc, source)
    require(set(mates) == {"Angle", "Coincident"}
            and all(not joint.ExpressionEngine and joint.Offset1.isIdentity() and joint.Offset2.isIdentity()
                    for joint in mates.values()), "Keep both original native datum mates and their offsets")
    angle = mates["Angle"].Angle.Value
    require((placement.Base - App.Vector(0, 0, 25)).Length < 1e-7
            and placement.Rotation.isSame(App.Rotation(App.Vector(1, 0, 0), angle), 1e-7)
            and all(link.ScaleVector == App.Vector(1, 1, 1) and not link.ExpressionEngine and link.Visibility
                    for link in asmcore.components(assembly))
            and fixed.Placement.isIdentity() and mover.Placement.isIdentity(),
            "Keep the solved rotation, spacing and component frames")
    fixed_source, moving_source = (source_part(body, source.parent) for body in (fixed, mover))
    require(fixed_source != moving_source, "Keep the distinct original native component source files")
    require(_cylinder_dimensions(fixed) == (10., 15.) and _same_solid(fixed, fixed_source)
            and native_composed_body.stack(mover) is not None,
            "Keep the fixed editable cylinder and the original bracket feature stack")
    return fixed, mover, fixed_source, moving_source, angle


def restore(doc, source, asm_mates):
    try:
        source = Path(source).resolve()
        if not asm_mates or {mate.kind for mate in asm_mates} != {"Coincident", "Angle"}:
            return
        from swstyle import asmcore
        assembly = asmcore.assembly_of(doc)
        if assembly is None or not any(native_composed_body.stack(getattr(link, "LinkedObject", None))
                                       for link in asmcore.components(assembly) if getattr(link, "LinkedObject", None)):
            return
        fixed, mover, fixed_source, moving_source, angle = bundle(doc, source)
        native = part.reference_shape(part.exact_bodies(str(moving_source), use_bridge=False))
        require(matches_body_set(mover.Shape, native, 3), "The editable component must match its native solid roles")
        profile_state = native_composed_body.source_state(mover, moving_source)
        source_angle = next(angle_degrees(mate.value_si) for mate in asm_mates if mate.kind == "Angle")
        require(isclose(angle, source_angle, rel_tol=0, abs_tol=1e-8), "The linked driving angle differs from its native value")
        state = {"assembly": digest(source), "fixed": digest(fixed_source), "fixed_leaf": fixed_source.name,
                 "mover_leaf": moving_source.name, "mover_state": profile_state}
    except (AttributeError, KeyError, OSError, TypeError, ValueError, StructError, ParseError):
        return
    doc.Meta = {**doc.Meta, MARKER: json.dumps(state, sort_keys=True)}


def bounds(body_shape):
    box = body_shape.BoundBox
    return tuple(value / 1000. for value in (box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax))


def assembled_bounds(fixed, mover, angle):
    posed = mover.Shape.copy()
    posed.Placement = App.Placement(App.Vector(0, 0, 25), App.Rotation(App.Vector(1, 0, 0), angle)) * posed.Placement
    baseline, transformed = bounds(fixed.Shape), bounds(posed)
    return tuple(min(a,b) if index < 3 else max(a,b)
                 for index, (a,b) in enumerate(zip(baseline, transformed, strict=True)))


def write(doc, target, published):
    from .native_complex_assembly_records import write_assembly

    source = Path(doc.Meta["FreeWorksSource"]).resolve()
    state = json.loads(doc.Meta[MARKER])
    require(digest(source) == state["assembly"], "The native assembly file changed since Open")
    fixed, mover, fixed_source, moving_source, angle = bundle(doc, source)
    require(fixed_source.name == state["fixed_leaf"] and moving_source.name == state["mover_leaf"]
            and digest(fixed_source) == state["fixed"], "The original native assembly component references changed")
    require(published is not None, "The native assembly target is unavailable")
    fixed_target, mover_target = (target.with_name(item.name) for item in (fixed_source, moving_source))
    copyfile(fixed_source, fixed_target)
    require(digest(fixed_target) == state["fixed"], "The fixed native component changed while writing the bundle")
    native_composed_body.write_body(mover, mover_target, moving_source, state["mover_state"])
    write_assembly(source, target, published, fixed_source, moving_source, angle,
                   bounds(fixed.Shape), bounds(mover.Shape), assembled_bounds(fixed, mover, angle))
