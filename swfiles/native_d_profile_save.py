# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the native sketch drivers and blind Pad length of a 2024 D-profile part."""
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from uuid import UUID

from .native_archive_cache import omit_display
from .native_body_position import CONFIG, HISTORY, PARTITION, codecs, require
from .native_corner_mirror_labels import _model_handle, document_stamp, model_leaf
from .native_counterbore_pmi import INSTANCE, PMI, caption_string
from .native_d_profile_partition import edit_partition
from .native_d_profile_records import edit_records
from .native_file_title_metadata import STREAM as FILE_INFO, rewrite_file_identity
from .native_grid_labels import MODEL_HEADER, _wide
from .native_grid_restored_rows import restored_display_rows
from .native_loft_author import _check_leaf
from .native_obround_config import reframe_title
from .native_obround_origin_view import append_signature
from .native_obround_pmi_identity import _CONFIG, _OWNER_FIELD, _ROW_HEAD, _string
from .native_obround_pocket_annotations import _pack
from .native_obround_pocket_save import INDEX, MANAGER, _index
from .native_obround_thumbnails import omit_stale_thumbnails
from .native_pattern_mirror_save import _body_touched, _default_tree_rows, _origin_axis
from .native_patterned_pmi import _database, read_hash_rows
from .native_ujoint_bundle import _model_state
from .part_save_version import format_from_streams
from .sldtree import read_tree


MARKER = "FreeWorksNativeDProfilePad"
STATE = MARKER + "State"
_DEPTH_STATE = "H1:"


def pad_depth(tree):
    pad, = [f for f in tree["features"] if f["type"] == "Extrusion"]
    depth = pad["depth"]
    driver, = pad["dimensions"]
    require(isfinite(depth) and depth > 0 and driver["name"] == "D1@" + pad["name"]
            and isclose(driver["system_value"], depth / 1000, abs_tol=1e-14, rel_tol=0),
            "The blind Pad length differs from its native driving dimension")
    return depth


def definition(tree):
    require(not tree.get("errors"), "The native D-profile tree has unresolved features")
    active = [feature for feature in tree["features"] if feature.get("kind") != "plane"]
    require(len(active) == 2 and not any(f.get("suppressed") for f in active),
            "Expected one native D sketch and its Pad")
    sketch, pad = active
    require(sketch["type"] == "ProfileFeature" and pad["type"] == "Extrusion"
            and pad["kind"] == "extrude" and pad["end"] == "blind"
            and pad["operation"] == "join" and pad["parents"] == [sketch["name"]]
            and not any(pad.get(k) for k in ("reverse", "both_directions", "draft", "second_end", "thin", "start")),
            "Expected a forward blind D-profile Pad")
    pad_depth(tree)
    profile = sketch["sketch"]
    require(len(profile["segments"]) == len(profile["native_shared_endpoints"]) == 2,
            "Expected the shared endpoints of the chord and the circular arc")
    drivers = {kind: (label, value) for label, kind, _, value in profile["native_d_profile_drivers"]}
    require(set(drivers) == {"Radius", "Distance"} and len(profile["native_d_profile_drivers"]) == 2,
            "Expected both original D-profile sketch dimensions")
    return (sketch["name"], pad["name"], drivers["Radius"][0], drivers["Distance"][0]), (
        drivers["Radius"][1], drivers["Distance"][1])


def fingerprint(doc, body, names, *, legacy_depth=None, expected=None):
    import FreeCAD as App
    from .native_d_profile_constraints import _points, _same, _slots

    stack = [o for o in body.Group if o.TypeId != "PartDesign::Plane"]
    require(len(stack) == 2, "Save other features in this D-profile body as FCStd")
    sketch, pad = stack
    require(pad.TypeId == "PartDesign::Pad" and sketch.TypeId == "Sketcher::SketchObject"
            and pad.Profile[0] == sketch and body.Tip == pad and (sketch.Label, pad.Label) == names[:2]
            and getattr(sketch, "FreeWorksNativeDProfile", False) and sketch.FullyConstrained,
            "Expected the original fully constrained sketch and its Pad")
    line, arc, radial, length, branches, base_y = _slots(sketch)
    rows = sketch.Constraints
    radius, chord = (sketch.getDatum(i).Value for i in (radial, length))
    require((rows[radial].Name, rows[length].Name) == names[2:] and base_y == -10
            and rows[branches[0]].IsActive == (chord != 2 * radius),
            "The named dimensions or sketch attachment changed")
    low, middle, high = _points(radius, chord, base_y)
    segment, curve = (sketch.Geometry[i] for i in (line, arc))
    require(segment.TypeId == "Part::GeomLineSegment" and curve.TypeId == "Part::GeomArcOfCircle"
            and not sketch.getConstruction(line) and not sketch.getConstruction(arc)
            and _same(segment.StartPoint, low) and _same(segment.EndPoint, high)
            and _same(curve.StartPoint, low) and _same(curve.EndPoint, high)
            and _same(curve.Axis, App.Vector(0, 0, 1))
            and isclose(curve.Radius, radius, rel_tol=0, abs_tol=1e-7)
            and _same(curve.value((curve.FirstParameter + curve.LastParameter) / 2), middle),
            "The solved D profile differs from its two driving dimensions")

    def normalize(root):
        constraints = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain")
        geometries = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry")
        require(len(constraints) == 9 and len(geometries) == 2, "The persisted D profile changed")
        for index in (radial, length):
            constraints[index].set("Value", "dimension")
        for index in branches:
            constraints[index].set("IsActive", "branch")
        # Only the coordinates checked against the live analytic solution may vary.
        # Keep the geometry IDs, construction flags, names and all attachment references.
        for index, kind, fields in (
            (line, "LineSegment", ("StartX", "StartY", "StartZ", "EndX", "EndY", "EndZ")),
            (arc, "ArcOfCircle", ("CenterX", "CenterY", "CenterZ", "NormalX", "NormalY",
                                  "NormalZ", "AngleXU", "Radius", "StartAngle", "EndAngle"))):
            element = geometries[index].find(kind)
            require(element is not None and all(k in element.attrib for k in fields),
                    "Unexpected serialized D-profile curve")
            for field in fields:
                element.set(field, "solved")

    allowed = {body.Name: {"Shape"}, sketch.Name: {"Shape"}, pad.Name: {"Shape", "AddSubShape"}}
    allowed.update({o.Name: {"Shape"} for o in body.Group if o.TypeId == "PartDesign::Plane"})
    normalizers = {o.Name: _origin_axis for o in body.Origin.OriginFeatures if o.TypeId == "App::Line"}
    normalizers.update({body.Name: _body_touched, sketch.Name: normalize})
    if legacy_depth is None:
        allowed[pad.Name].add("Length")
    else:
        def original_length(root):
            value = root.find(".//Property[@name='Length']/Float")
            require(value is not None, "The stored Pad length is missing")
            value.set("value", format(legacy_depth, ".16f"))
        normalizers[pad.Name] = original_length
    omit = (*_default_tree_rows(doc, body), *restored_display_rows(doc, body))
    opts = dict(editable_properties=allowed, property_normalizers=normalizers, omitted_objects=omit,
                stable_body_link=True, stable_planar_attacher=True)
    return append_signature(doc, body, _model_state, opts, expected), (radius, chord)


def remember(doc, body, path, tree):
    try:
        names, native = definition(tree)
        digest, live = fingerprint(doc, body, names)
        require(isclose(body.Tip.Length.Value, pad_depth(tree), abs_tol=1e-8, rel_tol=0)
                and all(isclose(a, b, abs_tol=1e-8, rel_tol=0) for a, b in zip(native, live)),
                "The D-profile sketch differs from its native dimensions")
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RuntimeError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(Path(path).read_bytes()).hexdigest(), STATE: _DEPTH_STATE + digest}


def _local_pmi(data, stem, names):
    sketch, pad, radius, chord = names
    owners = {radius + "@" + sketch: 10, chord + "@" + sketch: 11, "D1@" + pad: 0}
    rows = read_hash_rows(data)[::-1]
    require(len(rows) == 3 and data[15:] == _database(rows)[15:], "Unknown D-profile annotation table")
    local = []
    for key, row in rows:
        require(str(UUID(key.decode())).encode() == key and row.startswith(_ROW_HEAD)
                and row.count(_OWNER_FIELD) == 1, "Invalid D-profile annotation")
        caption, _ = _string(row, len(_ROW_HEAD))
        require(caption.decode() in owners, "Unexpected D-profile annotation owner")
        bare = f"<objID={owners.pop(caption.decode())}>".encode()
        offset = row.index(_OWNER_FIELD) + len(_OWNER_FIELD)
        owner, end = _string(row, offset)
        require(row[end:] == INSTANCE, "Unknown fields on the D-profile dimension")
        if owner != bare:
            require(owner == bare + _CONFIG + (stem + ".SLDPRT>").encode(),
                    "The D-profile dimension belongs to another document")
            row = row[:offset] + caption_string(bare) + row[end:]
        local.append((key, row))
    return data if local == rows else _pack(data, local)


def write(doc, body, source, target, same_solid):
    _check_leaf(target.name)
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], "The original D-profile file changed since opening")
    tree = read_tree(str(source))
    names, old = definition(tree)
    old_depth, depth = pad_depth(tree), body.Tip.Length.Value
    require(isfinite(depth) and depth > 0, "The blind Pad length must be positive and finite")
    expected = doc.Meta[STATE]
    if expected.startswith(_DEPTH_STATE):
        expected = expected[len(_DEPTH_STATE):]
        digest, live = fingerprint(doc, body, names, expected=expected)
        matches = digest == expected
    else:
        legacy, _ = fingerprint(doc, body, names, legacy_depth=old_depth, expected=expected)
        matches = legacy == expected
        digest, live = fingerprint(doc, body, names)
    require(matches, "Save changes beyond the D-profile radius, chord and Pad length as FCStd")
    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    base = {k: entry.expanded for k, entry in archive.streams.items()}
    require(format_from_streams(base) == 17000 and base["Header2"] == base[MODEL_HEADER] and
            {k for k in base if k.startswith("Contents/Config-") and k.endswith(("-Partition", "-ResolvedFeatures"))}
            == {HISTORY, PARTITION}, "Expected one measured SOLIDWORKS 2024 D-profile configuration")
    dims = tuple(v / 1000 for v in (*old, *live))
    heights = dict(old_depth=old_depth / 1000, depth=depth / 1000)
    updated = {**base, **edit_records(base, *dims, **heights),
               PARTITION: edit_partition(base[PARTITION], *dims, **heights)}
    renamed = model_leaf(updated, target.name)
    stem, renamed[CONFIG] = reframe_title(updated[CONFIG], renamed[CONFIG])
    renamed[MANAGER], manager_name = _model_handle(updated[MANAGER], target.name)
    require(manager_name == stem, "The document manager belongs to a different model")
    if stem != target.stem:
        generated = _wide(stem + "@User Generated")
        if generated in renamed[MANAGER]:
            require(renamed[MANAGER].count(generated) == 1, "Unrecognized generated appearance owner")
            renamed[MANAGER] = renamed[MANAGER].replace(generated, _wide(target.stem + "@User Generated"))
        renamed[PMI] = _local_pmi(updated[PMI], stem, names)
    renamed[INDEX] = _index(base[INDEX], target.name, document_stamp(base), document_stamp(renamed))
    if FILE_INFO in base:
        renamed[FILE_INFO] = rewrite_file_identity(base[FILE_INFO], target.name)
    edits = {k: v for k, v in renamed.items() if v != base[k]}
    result = codec["rewrite_archive"](archive, edits, relocate=True) if edits else raw
    if old != live or old_depth != depth:
        result = omit_display(codec, codec["parse_archive"](result))
        result = omit_stale_thumbnails(codec, codec["parse_archive"](result))
    with target.open("xb") as handle:
        handle.write(result)
    returned = read_tree(str(target))
    reopened_names, saved = definition(returned)
    require(reopened_names == names and isclose(pad_depth(returned), depth, abs_tol=1e-8, rel_tol=0)
            and all(isclose(a, b, abs_tol=1e-8, rel_tol=0) for a, b in zip(saved, live))
            and same_solid(body, target), "The saved D profile differs from the edited tree or solid")
    return {MARKER: sha256(result).hexdigest(), STATE: _DEPTH_STATE + digest}

