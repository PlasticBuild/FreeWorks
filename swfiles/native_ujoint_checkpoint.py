# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate a restored U-Joint model by independently replaying its edits."""

from io import BytesIO
from math import isclose, isfinite
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

import FreeCAD as App

from . import assembly, native_nested_assembly
from . import native_ujoint_arm, native_ujoint_bundle, native_ujoint_female_yoke, native_ujoint_shaft, native_ujoint_yoke
from .native_ujoint_paths import ARM, KNOB, MALE, SHAFT


FLOATING = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+")
HISTORY_TAG = re.compile(r"(?<=;:H)-?[0-9a-f]+(?=[:;,])")
MATE_HISTORY_TAG = re.compile(r"(?<=;:H)-?[0-9a-f]+(?::[0-9a-f]+)?(?=[:;,])")
ASSEMBLY_TYPES = {"Assembly::AssemblyObject", "Assembly::AssemblyLink"}
MATE_REFERENCES = ("Reference1", "Reference2")


def _close_number(left, right):
    if {left, right} <= {"0", "-0", "+0"}:
        return True
    if not (FLOATING.fullmatch(left) or FLOATING.fullmatch(right)):
        return False
    try:
        a, b = float(left), float(right)
        return isfinite(a) and isfinite(b) and isclose(a, b, rel_tol=1e-12, abs_tol=1e-10)
    except ValueError:
        return False


def _same_geometry(left, right):
    if left.isNull() or right.isNull():
        return left.isNull() and right.isNull()
    # Compare the geometry and topology emitted by OCC without cached meshes.
    a = left.copy(False, False).exportBrepToString().split()
    b = right.copy(False, False).exportBrepToString().split()
    return len(a) == len(b) and all(x == y or _close_number(x, y) for x, y in zip(a, b, strict=True))


def _same_xml(left, right, *, geometry=False, verified_mate=False, history_tag=HISTORY_TAG):
    if left.tag != right.tag or left.attrib.keys() != right.attrib.keys() or left.text != right.text:
        return False
    geometry |= left.tag == "Property" and left.get("type") == "Part::PropertyGeometryList"
    if verified_mate and left.tag == "Property" and left.get("name") in MATE_REFERENCES:
        history_tag = MATE_HISTORY_TAG
    for key, value in left.attrib.items():
        other = right.get(key)
        if key == "shadow" and left.tag in {"Link", "Sub", "XLink"}:
            # Subobject indexes and the rest of the mapped name still agree.
            value, other = history_tag.sub("0", value), history_tag.sub("0", other)
        if value != other and not (geometry and _close_number(value, other)):
            return False
    return len(left) == len(right) and all(
        _same_xml(x, y, geometry=geometry, verified_mate=verified_mate, history_tag=history_tag)
        for x, y in zip(left, right, strict=True))


def _same_object(live, expected, *, verified_mate=False):
    # FreeCAD creates a new UUID for each internal assembly and occurrence.
    ignored = {"Uid"} if live.TypeId in ASSEMBLY_TYPES else set()
    shapes = {prop for prop in ("Shape", "AddSubShape") if prop in expected.PropertiesList}
    shape_cache = {f"{expected.Name}.{prop}.{ext}" for prop in shapes for ext in ("bin", "Map.txt")}
    with ZipFile(BytesIO(live.dumpContent())) as a, ZipFile(BytesIO(expected.dumpContent())) as b:
        members = set(a.namelist()) - shape_cache
        if members != set(b.namelist()) - shape_cache:
            return False
        content_a = native_ujoint_bundle._model_properties(a.read("Persistence.xml"), ignored)
        content_b = native_ujoint_bundle._model_properties(b.read("Persistence.xml"), ignored)
        if content_a != content_b and not _same_xml(fromstring(content_a), fromstring(content_b),
                                                   verified_mate=verified_mate):
            return False
        if any(a.read(member) != b.read(member) for member in members - {"Persistence.xml"}):
            return False
    return all(_same_geometry(getattr(live, prop), getattr(expected, prop)) for prop in shapes)


def _check_reference(live, expected):
    from swstyle import asmcore
    from .native_assembly_mate_restore import matches_original_reference

    live_objects = {obj.Name: obj for obj in live.Objects}
    if live_objects.keys() != {obj.Name for obj in expected.Objects}:
        raise ValueError("The restored assembly has a different feature or occurrence roster.")
    for ref in expected.Objects:
        obj = live_objects[ref.Name]
        if obj.TypeId != ref.TypeId:
            raise ValueError(f"The restored assembly has an unsupported change on {obj.Label}.")
        mate = hasattr(ref, "FwNativeMateId")
        if mate:
            # Recompute can change the history generation on the same face.
            # Allow it only after checking the actual native mate operands.
            for side in MATE_REFERENCES:
                current, original = getattr(obj, side), getattr(ref, side)
                if (not current or current[0] is None
                        or (current[0].Name, tuple(current[1])) != (original[0].Name, tuple(original[1]))
                        or not matches_original_reference(obj, current)):
                    raise ValueError(f"The restored assembly changed the original support of {obj.Label}.")
            if obj.Suppressed or not asmcore.satisfied(obj):
                raise ValueError(f"The restored assembly mate {obj.Label} is unsolved.")
        if not _same_object(obj, ref, verified_mate=mate):
            raise ValueError(f"The restored assembly has an unsupported change on {obj.Label}.")


def _replay(reference, source, changes):
    for leaf, _, value, _, options, _, _ in changes:
        quantity = App.Units.Quantity(f"{value} mm")
        if leaf == KNOB:
            native_ujoint_bundle._knob(reference, source).Tip.Angle = value
        elif leaf == SHAFT:
            body, _ = native_ujoint_bundle._shaft(reference, source)
            body.Tip.Size = quantity
            if "radii_mm" in options:
                for obj, radius in zip(native_ujoint_shaft._live_rounds(body), options["radii_mm"], strict=True):
                    obj.Radius = radius
        elif leaf == ARM:
            body, _ = native_ujoint_bundle._arm(reference, source)
            native_ujoint_arm.live_driver(body)[0].setDatum("D1", quantity)
        else:
            body, = (obj for name, _, obj, _, _ in native_ujoint_bundle._yoke_states(reference, source)
                     if name == leaf)
            if leaf == MALE:
                native_ujoint_yoke.live_chamfer(body).Size = quantity
            else:
                sketch, _, _ = native_ujoint_female_yoke._live_slot(body, allow_width=True)
                sketch.setDatum(options["dimension"], quantity)
    reference.recompute()


def validate(doc, source, folder, changes):
    """Require the original editable assembly plus exactly the replayed dimensions."""
    active = App.ActiveDocument
    try:
        with TemporaryDirectory(prefix="checkpoint-", dir=folder) as temp:
            checkpoint = str(Path(temp) / "FreeWorksReference.FCStd")
            clean = str(Path(temp) / "FreeWorksOriginal.FCStd")
            reference = App.newDocument("FreeWorksReference", hidden=True, temp=True)
            try:
                reference.Label = source.stem
                root = assembly.read_tree(str(source))
                native_nested_assembly.open_tree(reference, root, str(source), True,
                                                 pin_source=False, read_mates=True)
                if changes:
                    reference.saveCopy(clean)
                _replay(reference, source, changes)
                reference.saveCopy(checkpoint)
            finally:
                App.closeDocument(reference.Name)
            # Some derived topology depends on whether the edit happened before
            # or after FreeCAD restored its document. Verify either replay.
            error = _compare_checkpoint(doc, checkpoint, source)
            if error is not None and (not changes or _compare_checkpoint(doc, clean, source, changes) is not None):
                raise error
    finally:
        if active is not None and App.ActiveDocument != active:
            App.setActiveDocument(active.Name)


def _compare_checkpoint(doc, path, source, changes=()):
    restored = App.openDocument(path, True)
    try:
        restored.recompute()
        if changes:
            _replay(restored, source, changes)
        try:
            _check_reference(doc, restored)
        except ValueError as error:
            return error
        return None
    finally:
        App.closeDocument(restored.Name)
