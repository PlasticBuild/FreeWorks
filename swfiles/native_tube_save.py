# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save edits to the selected configuration of an indexed native square tube."""
from hashlib import sha256
from math import isclose, isfinite

from .native_body_position import codecs, read_source, require
from .native_grid_restored_rows import restored_display_rows
from .native_obround_origin_view import append_signature
from .native_pattern_mirror_save import _body_touched, _default_tree_rows, _origin_axis
from .native_stepped_pad_save import _normalized_float
from .native_ujoint_bundle import _model_state
from .part_save_version import format_from_streams
from .sldtree import read_tree
from .sldtree.configured_tube import _ENDS

MARKER = "FreeWorksNativeConfiguredTube"
STATE = MARKER + "State"


def definition(tree):
    sketches = [row for row in tree["features"] if "sketch" in row]
    pads = [row for row in tree["features"] if row["type"] == "Extrusion"]
    require(len(sketches) == len(pads) == 1 and not tree["errors"], "Unresolved native tube features")
    profile = sketches[0]["sketch"]["native_tube_profile"]
    return (*(profile["dimensions"][key] for key in ("D1", "D2", "D3")), pads[0]["depth"])


def _normalize_profile(dimensions):
    wall, height, width, _ = dimensions
    points = ((0, 0), (width, height), (0, height), (width, 0),
              (wall, wall), (width-wall, wall), None,
              (width-wall, height-wall), (wall, height-wall))
    def normalize(root):
        lines = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry/LineSegment")
        require(len(lines) == len(_ENDS), "The original tube has eight straight edges")
        for line, (a, b) in zip(lines, _ENDS):
            for prefix, point in (("Start", points[a]), ("End", points[b])):
                for axis, value in zip(("X", "Y", "Z"), (*point, 0)):
                    _normalized_float(line, prefix + axis, value)
        for i, dim in enumerate(dimensions[:3], 1):
            driver, = root.findall(f".//Property[@name='Constraints']/ConstraintList/Constrain[@Name='D{i}']")
            _normalized_float(driver, "Value", dim)
        # The remaining three wall spacings are driven by expressions pointing to D1.
        # Their owners and the expressions themselves remain in the model fingerprint.
        for kind, first, second in ((7, 5, 4), (8, 6, 3), (7, 2, 7)):
            linked, = root.findall(f".//Constrain[@Name=''][@Type='{kind}'][@IsInVirtualSpace='1']"
                                   f"[@First='{first}'][@Second='{second}'][@FirstPos='1'][@SecondPos='1']")
            _normalized_float(linked, "Value", wall)
    return normalize


def fingerprint(doc, body, expected=None):
    pad = body.Tip
    require(pad.TypeId == "PartDesign::Pad" and pad.Label == "Boss-Extrude1" and len(pad.Profile) > 0,
            "The original tube Pad must remain the last feature")
    sketch = pad.Profile[0]
    require(sketch.Label == "Sketch1" and sketch.FullyConstrained and sketch.GeometryCount == 8,
            "The tube's original sketch is no longer fully constrained")
    dims = {c.Name: sketch.getDatum(i).Value for i, c in enumerate(sketch.Constraints) if c.Name and sketch.getDriving(i)}
    require(set(dims) == {"D1", "D2", "D3"}, "The original tube needs three driving sketch dimensions")
    values = (dims["D1"], dims["D2"], dims["D3"], pad.Length.Value)
    require(all(isfinite(v) and v > 0 for v in values) and 2 * values[0] < min(values[1:3]),
            "The tube wall must be thinner than half of both outside dimensions")
    normalizers = {o.Name: _origin_axis for o in body.Origin.OriginFeatures if o.TypeId == "App::Line"}
    normalizers.update({sketch.Name: _normalize_profile(values), body.Name: _body_touched})
    editable = {sketch.Name: {"Shape"}, pad.Name: {"Shape", "AddSubShape", "Length"}, body.Name: {"Shape"}}
    options = dict(editable_properties=editable, property_normalizers=normalizers,
                   omitted_objects=(*_default_tree_rows(doc,body), *restored_display_rows(doc,body)),
                   stable_body_link=True, stable_planar_attacher=True)
    return append_signature(doc, body, _model_state, options, expected), values


def _equal(a, b):
    return len(a) == len(b) and all(isclose(x, y, abs_tol=1e-8, rel_tol=0) for x, y in zip(a, b))


def remember(doc, body, source, tree):
    try:
        state, values = fingerprint(doc, body)
        require(_equal(definition(tree), values), "Native and reopened tube drivers disagree")
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RuntimeError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(read_source(source)).hexdigest(), STATE: state}


def write(doc, body, source, target, version):
    from .native_archive_cache import omit_display
    from .native_configured_part_index import saved_part_index
    from .native_configured_tube import overrides, rewrite_overrides
    from .native_obround_thumbnails import omit_stale_thumbnails
    from .native_tube_geometry import rewrite_partition
    from .native_tube_history import rewrite_history
    from .native_named_configuration_records import active_part_scope
    from .part import ACTIVE_CONFIGURATION, configured_bodies
    from struct import unpack_from

    raw = read_source(source)
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], "The native tube source changed since import")
    state, live = fingerprint(doc, body, doc.Meta[STATE])
    require(state == doc.Meta[STATE], "The tube has edits outside its original sketch and Pad dimensions")
    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    streams = {key: row.expanded for key, row in archive.streams.items()}
    require(format_from_streams(streams) == version, "Save the configured tube in its original SOLIDWORKS year")
    available = {int(k.split("-")[1]) for k in streams if k.startswith("Contents/Config-") and k.endswith("-Partition")}
    configs, active, _ = saved_part_index(streams, available)
    name = doc.Meta[ACTIVE_CONFIGURATION]
    selected, = [i for i, (label, _) in configs.items() if label == name]
    require(selected in available, "This configuration has no stored geometry")
    before = definition(read_tree(str(source), configuration=selected))
    prefix = f"Contents/Config-{selected}"
    updated = {}
    changed = not _equal(before, live)
    if changed:
        stored = overrides(streams)[selected][1]
        new_driver = any(f"D{i}" not in stored and abs(old-new) > 1e-8
                         for i, (old, new) in enumerate(zip(before[:3], live[:3]), 1))
        require(not new_driver or available - {selected} <= configs.keys(),
                "Cannot introduce a shared parameter override while another stored tube configuration is stale")
        siblings = {i: definition(read_tree(str(source), configuration=i))
                    for i in available - {selected}} if new_driver else {}
        updated["Contents/CnfgObjs"] = rewrite_overrides(streams, selected, before, live, sibling_dimensions=siblings)
        updated[prefix+"-ResolvedFeatures"] = rewrite_history(streams[prefix+"-ResolvedFeatures"], before, live, version)
        updated[prefix+"-Partition"] = rewrite_partition(streams[prefix+"-Partition"], before, live)
        from .native_tube_bounds import rewrite_bounds
        updated.update(rewrite_bounds(streams, selected, before, live, active))
    from .native_tube_index import rewrite_index
    updated.update(rewrite_index({**streams, **updated}, selected, before, live, target.name, source_streams=streams))
    if selected != active:
        from .native_body_position import KEYWORDS
        from .native_tube_activation import activate
        from .native_tube_index import FILE_INFO, INDEX, _index_identity, retarget_bom, retarget_keywords
        previous = siblings.get(active) if changed else None
        if previous is None:
            previous = definition(read_tree(str(source), configuration=active))
        updated.update(activate({**streams, **updated}, selected))
        merged = {**streams, **updated}
        updated[KEYWORDS] = retarget_keywords(merged[KEYWORDS], previous, live)
        if version == 17000:
            prior_title = _index_identity(merged[INDEX])[1]
            updated[FILE_INFO] = retarget_bom(merged[FILE_INFO], active, selected, prior_title)
    data = codec["rewrite_archive"](archive, updated, relocate=True) if updated else raw
    if changed or selected != active:
        cooked = codec["parse_archive"](data)
        data = omit_display(codec, cooked)
        if "Preview" in cooked.streams or "PreviewPNG" in cooked.streams:
            require("Preview" in cooked.streams, "Missing the tube's companion DIB thumbnail")
            size = unpack_from("<ii", cooked.streams["Preview"].expanded, 8)
            require(all(0 < d <= 16384 for d in size), "Invalid tube thumbnail dimensions")
            data = omit_stale_thumbnails(codec, codec["parse_archive"](data), dib_size=size)
    with target.open("xb") as output:
        output.write(data)
    written_slot, written_name, saved = active_part_scope(target)
    require((written_slot,written_name) == (selected,name) and _equal(definition(read_tree(str(target), configuration=selected)), live),
            "Exported tube configuration or its driving dimensions changed")
    for i in available - {selected}:
        for member in ("ResolvedFeatures","Partition"):
            key = f"Contents/Config-{i}-{member}"
            if member == "ResolvedFeatures":
                from .native_tube_index import INDEX, sibling_history_matches
                require(sibling_history_matches(streams[key], saved[key], streams[INDEX], target.name, edited=changed, slot=i),
                        "Another tube configuration's feature history changed on save")
            else:
                require(saved.get(key) == streams.get(key), "Another tube configuration changed on save")
    (_, exact, _), = configured_bodies(target, selected, data=saved)
    require(exact.isValid() and len(exact.Solids) == 1 and body.Shape.isValid()
            and body.Shape.cut(exact).Volume + exact.cut(body.Shape).Volume < 2e-5,
            "The exported tube solid differs from the edited configuration")
    return sha256(data).hexdigest()

