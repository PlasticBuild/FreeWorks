# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the measured native rounded revolve while editing its driving angle."""

from hashlib import sha256
import json
from math import degrees, isclose, radians
from pathlib import Path
from struct import unpack_from
from xml.etree.ElementTree import ParseError

from .native_counterbore_write_records import tools
from .native_partial_revolve_bounds import retarget_bounds
from .native_partial_revolve_geometry import write_partial_partition
from .native_partial_revolve_parameters import HISTORY, inspect_history, parameter_replacements
from .native_rebuild_partial_geometry import PRIMARY_BYTES as REBUILT_PRIMARY_BYTES
from .sldtree.keywords import _parse_xml
from .sldtree.reader import MAX_FILE_SIZE


MARKER = "FreeWorksNativePartialRevolve"
SOURCE_PIN = "FreeWorksNativePartialRevolveSource"
PARTITION = "Contents/Config-0-Partition"
PART_INDEX = "swXmlContents/Features"
NS = "{http://www.solidworks.com/sw2003/schema}"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _read_source(path):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_FILE_SIZE + 1)
    require(0 < len(data) <= MAX_FILE_SIZE, "The original native revolve is outside the supported file size")
    return data


def _part_streams(archive):
    streams = {name: row.expanded for name, row in archive.streams.items()}
    require("_MO_VERSION_17000/Biography" in streams
            and {name for name in streams if name.endswith("ResolvedFeatures")} == {HISTORY},
            "Expected the measured single-configuration native revolve history")
    index = _parse_xml(streams[PART_INDEX])
    configurations = index.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    files = index.findall(f"{NS}swHeader/{NS}swFile")
    require(index.tag == NS + "swSolidWorks" and index.get("swVersion") in (None, "17000")
            and len(configurations) == len(files) == 1 and files[0].get("swDocType") == "PART"
            and all(configurations[0].get(key) == value for key, value in (
                ("swID", "0"), ("swName", "Default"), ("swMostRecentConfiguration", "YES"),
                ("swConfigurationNeedsUpdate", "NO"), ("swDefeatureConfiguration", "NO"))),
            "Expected the measured resolved Default configuration")
    return streams


def _rewrite_streams(codec, archive, streams, replacements):
    edits = {key: value for key, value in replacements.items() if value != streams[key]}
    if not edits:
        return archive.data, streams
    result = codec["rewrite_archive"](archive, edits, relocate=True)
    parsed = codec["parse_archive"](result)
    checked = {name: row.expanded for name, row in parsed.streams.items()}
    require(tuple(parsed.streams) == tuple(archive.streams) and checked == {**streams, **edits},
            "The written native revolve failed archive readback")
    for name in archive.streams.keys() - edits.keys():
        before, after = archive.streams[name], parsed.streams[name]
        require(archive.data[before.local:before.end] == result[after.local:after.end],
                f"The native revolve changed an unrelated packed stream {name}")
    return result, checked


def _primary_size(partition):
    return unpack_from("<I", partition, 20)[0] if len(partition) >= 36 else 0


def rewrite(source_bytes, target_degrees, *, primary_only=False):
    """Return native bytes for the measured unchanged sketch and edited sweep."""
    codec, _ = tools()
    archive = codec["parse_archive"](source_bytes)
    streams = _part_streams(archive)
    original = inspect_history(streams[HISTORY])
    previous = degrees(original.radians)
    partition = streams[PARTITION]
    rebuilt = _primary_size(partition) == REBUILT_PRIMARY_BYTES
    if isclose(target_degrees, 360., rel_tol=0., abs_tol=1e-10):
        return _close_revolve(codec, archive, streams, previous, rebuilt=rebuilt)
    angle = radians(target_degrees)
    parameters = parameter_replacements(streams, angle)
    # Decoding the same radian value can round its degree spelling by one ULP.
    # Let the authoritative parameter decide whether geometry needs an edit.
    if not parameters:
        target_degrees = previous
    bounded = retarget_bounds(streams, previous, target_degrees)
    if rebuilt:
        from .native_partial_revolve_bounds import HEADER, LW
        from .native_revolve_header_journal import fit_header_journal

        fit_header_journal(streams[HEADER], streams[LW][:4])
        geometry = _edit_rebuilt_partition(partition, streams[HISTORY], original, previous, target_degrees, primary_only)
    else:
        geometry = write_partial_partition(partition, previous, target_degrees, primary_only=primary_only)
    result, checked = _rewrite_streams(codec, archive, streams, {**parameters, **bounded, PARTITION: geometry})
    if result == source_bytes:
        return result
    written = inspect_history(checked[HISTORY])
    require(written.feature_id == original.feature_id and written.feature_name == original.feature_name
            and isclose(written.radians, angle, rel_tol=0., abs_tol=1e-14)
            and not parameter_replacements(checked, angle), "The written native revolve failed readback")
    if rebuilt and parameters:
        result, _ = _omit_native_graphics(codec, streams, result, checked)
    return result


def _edit_rebuilt_partition(partition, history, opening, before, after, primary_only):
    from .native_rebuild_partial_geometry import write_native_202_partial_partition

    producer, revision = _history_axis_binding(history, opening)
    return write_native_202_partial_partition(partition, before, after, producer=producer,
                                              axis_revision=revision, primary_only=primary_only)


def _history_axis_binding(history, opening):
    from .sldtree import sketch_markers
    from .sldtree.archive import read_classes, read_names
    from .sldtree.stock_axis import read_stock_axis

    names = read_names(history)
    owners = [name for name in names if name.object_id == opening.feature_id and name.value == opening.feature_name]
    require(len(owners) == 1, "The rebuilt native revolve has ambiguous feature ownership")
    axis = read_stock_axis(history, owners[0], len(history), names, read_classes(history), 17000, sketch_markers)
    stamp, = unpack_from("<I", history, axis["axis_frame"] + 135)
    return (opening.feature_id, stamp), axis["axis_cache"]


def _omit_native_graphics(codec, streams, result, checked):
    from .native_partial_revolve_bounds import graphics_omitted
    from .native_revolve_archive import stock_graphics_match, without_stock_graphics

    if graphics_omitted(streams):
        return result, checked
    require(stock_graphics_match(streams), "The rebuilt revolve source has unqualified display data")
    return without_stock_graphics(codec, codec["parse_archive"](result))


def _close_revolve(codec, archive, streams, previous, *, rebuilt):
    from .native_full_revolve_geometry import qualify_full_partition
    from .native_full_revolve_history import inspect_full_history
    from .native_full_revolve_records import qualify_full_metadata
    from .native_inverse_revolve_bounds import retarget_inverse_bounds
    from .native_inverse_revolve_geometry import write_partial_to_full_partition
    from .native_inverse_revolve_history import inverse_metadata
    from .native_revolve_archive import stock_graphics_match

    if rebuilt:
        from .native_stock_revolve_history import inverse_stock_later_metadata

        replacements = inverse_stock_later_metadata(streams)
    else:
        replacements = inverse_metadata(streams)
    replacements.update(retarget_inverse_bounds(streams, previous))
    history = replacements[HISTORY]
    full_turn = inspect_full_history(history)
    axis_revision, = unpack_from("<I", history, full_turn.axis + 163)
    if rebuilt:
        from .native_rebuild_full_geometry import write_native_202_to_full_partition

        stock_clock = None
        replacements[PARTITION] = write_native_202_to_full_partition(
            streams[PARTITION], previous, producer=full_turn.producer, axis_revision=axis_revision)
    else:
        stock_clock = unpack_from("<Ii", history, 6004) if axis_revision == 132 and stock_graphics_match(streams) else None
        replacements[PARTITION] = write_partial_to_full_partition(
            streams[PARTITION], previous, producer=full_turn.producer, axis_revision=axis_revision, stock_clock=stock_clock)
    result, checked = _rewrite_streams(codec, archive, streams, replacements)
    if rebuilt or stock_clock is not None:
        result, checked = _omit_native_graphics(codec, streams, result, checked)
    if rebuilt:
        from .native_full_revolve import rewrite as qualify_rebuilt_full

        require(qualify_rebuilt_full(result, 360.) == result, "The restored rebuilt full turn failed readback")
    else:
        qualify_full_metadata(checked)
        require(qualify_full_partition(checked[PARTITION]), "The generated full-turn native body failed typed readback")
    return result


def _design_state(body):
    from . import fctree

    tip = body.Tip
    require(tip is not None and tip.TypeId == "PartDesign::Revolution", "Keep the editable boss revolve")
    profile = tip.Profile[0]
    require(profile is not None and profile.TypeId == "Sketcher::SketchObject" and not any(tip.Profile[1] or ())
            and profile.GeometryCount == 6 and sum(profile.getConstruction(i) for i in range(6)) == 1,
            "Keep the original rounded sketch and its construction axis")
    axis = tip.ReferenceAxis
    require(axis[0] == profile and tuple(axis[1]) in {("Axis",), ("Axis0",)}
            and not tip.Reversed and not tip.Midplane and tip.Refine,
            "Keep the original one-direction sketch-axis revolve")
    ignored = {"PartDesign::Plane", "PartDesign::Line"}
    require([item for item in body.Group if item.TypeId not in ignored] == [profile, tip],
            "Keep the original sketch and boss revolve feature stack")
    objects = (body, *body.Group)
    require(not any(obj.ExpressionEngine for obj in objects), "Keep the original expression-free revolve and sketch")
    return {"sketch": fctree.sketch_data(profile), "constraint_count": profile.ConstraintCount,
            "side_type": str(getattr(tip, "SideType", "")),
            "placements": [(obj.Name, obj.Label, obj.TypeId, str(obj.Placement)) for obj in objects]}


def _state_signature(state):
    return sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def _signature(body):
    return _state_signature(_design_state(body))


def _selected_angle(tree):
    features = tree.get("features", ())
    if not features or features[-1].get("kind") != "revolve":
        return
    operation = features[-1]
    axis = operation.get("revolution_axis", {})
    if axis.get("entity_index") != 4 or axis.get("profile_id") != 26:
        return
    return degrees(operation.get("angle", 0.))


def remember(doc, body, source, tree):
    from . import public_annular_revolve

    if public_annular_revolve.remember(doc, body, source, tree, MARKER, SOURCE_PIN):
        return
    from . import native_revolve_inner_profile as inner_profile

    selected = _selected_angle(tree)
    if selected is None or not 180 < selected < 270:
        return
    try:
        data = _read_source(source)
        state = _signature(body)
        require(isclose(body.Tip.Angle.Value, selected, abs_tol=1e-9, rel_tol=0.),
                "The rebuilt revolve does not carry its native driving angle")
        profile = inner_profile.remembered_signature(data, body, selected)
        if profile is None:
            require(rewrite(data, selected) == data, "The loaded native sweep differs from its source")
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, ParseError):
        return
    doc.Meta = {**doc.Meta, MARKER: state, SOURCE_PIN: sha256(data).hexdigest()}
    if profile is not None:
        doc.Meta = {**doc.Meta, inner_profile.PROFILE_MARKER: profile}


def _write(doc, body, target, marker, source_pin, save_angle):
    from .native_export import _same_solid

    require(_signature(body) == doc.Meta.get(marker), "Keep the native sketch and axis unchanged for this angle edit")
    source = doc.Meta["FreeWorksSource"]
    data = _read_source(source)
    require(sha256(data).hexdigest() == doc.Meta.get(source_pin), "The native revolve source changed after Open")
    result = save_angle(data, body.Tip.Angle.Value)
    with target.open("xb") as stream:
        stream.write(result)
    require(_same_solid(body, target), "The written native revolve differs from the edited FreeCAD solid")
    require(_read_source(source) == data, "The native revolve source changed while saving")


def write(doc, body, target):
    from . import public_annular_revolve

    if doc.Meta.get(public_annular_revolve.STATE):
        return public_annular_revolve.write(doc, body, target, MARKER, SOURCE_PIN)
    from . import native_revolve_inner_profile as inner_profile

    if inner_profile.has_profile_edit(doc, body, MARKER):
        inner_profile.write(doc, body, target, SOURCE_PIN)
        return
    _write(doc, body, target, MARKER, SOURCE_PIN, rewrite)
