# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the depth of an editable stock component beside its two native face mates."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath

from swstyle import asmcore

from . import native_assembly_mate_restore as mates, native_delete_patch as patch
from .native_complex_assembly_records import require
from .native_concentric_assembly import _portable
from .native_grid_assembly import mate_identity, original_bundle
from .native_ujoint_bundle import _model_state


MARKER = "FreeWorksNativeBoreAssembly"


def _stock(members):
    (stock, path), = ((body, path) for body, path in members
                     if isinstance(getattr(body.Tip, "Proxy", None), patch.DeletePatch))
    return stock, path


def _fingerprint(doc, stock):
    allowed = patch.editable_depth_properties(stock)
    for joint in asmcore.mates(asmcore.assembly_of(doc)):
        for side, ref in enumerate((joint.Reference1, joint.Reference2), 1):
            if ref and ref[0].LinkedObject == stock and not getattr(joint, f"Detach{side}"):
                allowed.setdefault(joint.Name, set()).add(f"Placement{side}")
    material = doc.getObject("Material")
    placeholder = (getattr(getattr(material, "Proxy", None), "Type", None) == "SWStyle::Material"
                   and not (material.MaterialName or material.MaterialUUID or material.Density))
    return _model_state(doc, editable_properties=allowed,
                        omitted_objects=(material.Name,) if placeholder else ())


def _verify_joints(assembly, links, rows, fixed):
    owners = {item.Label for item in asmcore.grounded(assembly)}
    require(owners == {f"{stem}<{index}>" for _, alias in fixed
                       for stem, _, index in (alias.rpartition("-"),)},
            "Keep the original grounding of the two native components")
    joints = asmcore.mates(assembly)
    by_id = {getattr(joint, "FwNativeMateId", None): joint for joint in joints}
    require(len(joints) == len(by_id) == len(rows) and by_id.keys() == {row.native_id for row in rows},
            "Keep the original two native face mates")
    for row in rows:
        joint = by_id[row.native_id]
        require(joint.Label == row.name and asmcore.mate_type(joint) == row.kind
                and joint.FwNativeMateAlignment == row.alignment and not joint.Suppressed
                and asmcore.satisfied(joint), f"Keep the native mate {row.name} satisfied")
        for current, operand in zip((joint.Reference1, joint.Reference2), row.references, strict=True):
            owner, subelement = mates.reference(links, operand)
            require(current[0] == owner and set(current[1]) == {subelement},
                    f"Keep the original face references of {row.name}")


def _identity(rows):
    return tuple(mate_identity(replace(row, references=tuple(
        replace(ref, part=PureWindowsPath(ref.part).name.casefold()) for ref in row.references
    ))) for row in rows)


def remember(doc, assembly, path, rows, fixed):
    if len(rows) != 2 or tuple(row.kind for row in rows) != ("Coincident", "Concentric"):
        return
    source = Path(path).resolve()
    try:
        links, members = original_bundle(assembly, source.parent, rows[0])
        stock, stock_path = _stock(members)
        stock_state = patch.source_state(stock, stock_path, assembly_context=True)
        if stock_state is None:
            return
        _verify_joints(assembly, links, rows, fixed)
        state = dict(source=sha256(source.read_bytes()).hexdigest(), stock=stock_state,
                     depth=stock.Tip.BaseFeature.BaseFeature.Length.Value,
                     parts={file.name: sha256(file.read_bytes()).hexdigest() for _, file in members},
                     model=_fingerprint(doc, stock))
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: json.dumps(state, sort_keys=True)}


def write(doc, target, published):
    from . import assembly as reader

    state = json.loads(doc.Meta[MARKER])
    source = Path(doc.Meta["FreeWorksSource"]).resolve(strict=True)
    require(published is not None and published.name.casefold() == source.name.casefold()
            and published.parent.resolve() != source.parent,
            "Save the native two-mate assembly under its original name in a different folder")
    original = source.read_bytes()
    require(sha256(original).hexdigest() == state["source"], "The assembly source changed after Open")
    rows, fixed = mates.read(source, reader.read_tree(str(source)))
    assembly = asmcore.assembly_of(doc)
    links, members = original_bundle(assembly, source.parent, rows[0])
    stock, stock_path = _stock(members)
    _verify_joints(assembly, links, rows, fixed)
    require(_fingerprint(doc, stock) == state["model"],
            "Only the editable stock Pad depth can change in this two-mate layout")
    companions = {file: file.read_bytes() for _, file in members}
    require({file.name: sha256(data).hexdigest() for file, data in companions.items()} == state["parts"],
            "A native component source changed after Open")

    for file, data in companions.items():
        companion = target.with_name(file.name)
        if file == stock_path and stock.Tip.BaseFeature.BaseFeature.Length.Value != state["depth"]:
            patch.write_from_source(stock, companion, file, state["stock"], assembly_context=True)
        else:
            companion.write_bytes(data)
    target.write_bytes(_portable(original, published.name))
    saved, saved_fixed = mates.read(target, reader.read_tree(str(target)))
    require(_identity(saved) == _identity(rows) and saved_fixed == fixed,
            "The portable assembly changed the original mate or grounding records")
    require(source.read_bytes() == original and all(file.read_bytes() == data for file, data in companions.items()),
            "A source document changed during native Save As")
