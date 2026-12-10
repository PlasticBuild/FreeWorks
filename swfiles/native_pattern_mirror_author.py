# SPDX-License-Identifier: LGPL-2.1-or-later
"""First native 2024 save of an authored Pocket, linear pattern and feature Mirror."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import PureWindowsPath
from struct import pack, unpack_from
from xml.etree.ElementTree import fromstring, tostring
import zlib

from . import native_corner_mirror_labels as names
from . import native_corner_pattern_append as linear
from . import native_corner_pocket_author as corner
from .native_body_position import HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_mirror import _rename
from .native_corner_pocket_append import record_changes
from .native_corner_pocket_journal import _NEW
from .native_corner_replay_input import _keys, _name
from .native_counterbore_pmi import PMI
from .native_grid_labels import MODEL_HEADER, _replace_record, _wide, _xml
from .native_loft_author import TRIAL, _check_leaf, _encoders, _envelope
from .native_mirror_body_names import _attribute, _NameJournal, _rename_owned
from .native_pattern_mirror import is_pattern_mirror
from .native_pattern_mirror_save import _append, _default_tree_rows
from .sldtree import read_tree
from .sw2fc import xt


_STACK = (*corner.STACK, "PartDesign::LinearPattern", "PartDesign::FeaturePython")
_CANONICAL = {2: ("Notch array", 17.375), 3: ("Repeating notches", 12.125)}


def candidate(doc):
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    bodies = [obj for obj in doc.RootObjects if obj.TypeId == "PartDesign::Body"]
    if len(bodies) != 1 or not bodies[0].Tip:
        return False
    body = bodies[0]
    types = tuple(obj.TypeId for obj in body.Group)
    if types == _STACK[:5] and body.Tip == body.Group[-1]:
        # Other pattern writers handle different profiles and extents.
        plane = next((o for o in body.Origin.OriginFeatures if getattr(o, "Role", "") == "XY_Plane"), None)
        return eligible_for_panel(doc, body, body.Tip, plane)
    return types == _STACK and is_pattern_mirror(body.Tip)


@lru_cache(maxsize=1)
def _records():
    raw = (TRIAL / "stack-first-save-2024.bin").read_bytes()
    require(sha256(raw).hexdigest() == "056107355d9f25d8fef991122f06a81da6be0a16d56b4d39517b33f555c9d5ff",
            "The native corner pattern authoring records changed")
    return json.loads(zlib.decompress(raw))


def _pattern_streams(count):
    base = dict(corner._records(), ModelStamps=bytes(12))
    base["Header2"] = base[MODEL_HEADER]
    base = names.model_leaf(base, names.SELF)
    base[MODEL_HEADER], creator = names.authors(base[MODEL_HEADER])
    base["Header2"] = base[MODEL_HEADER]
    streams = record_changes(base, _records()[str(count)])
    streams[MODEL_HEADER], _ = names.authors(streams[MODEL_HEADER], creator)
    streams["Header2"] = streams[MODEL_HEADER]
    return streams


def _decode_body_names(primary, delta, expected):
    graph = codecs()[1]["decode"](xt, primary)
    require(graph.schema_name == _NEW and graph.encode(xt) == primary, "Unrecognized native stacked geometry")
    # A 3 x 2 Pocket grid followed by a Mirror has a 33,725-byte rollback stream.
    journal = _NameJournal(delta, graph, len(expected) + 2, max_bytes=65536)
    selected = []
    for index, state in enumerate(journal.replay()):
        bodies = [n for n in state.values() if n.type == 12]
        words = [n for n in state.values() if n.type == 98]
        require(len(bodies) == len(words) == int(index < len(expected)), "Unexpected stacked body-name ownership")
        if words:
            _attribute(state, _keys(state), words[0], bodies[0])
            require(_name(words[0]) == expected[index], "The original solid name disagrees with its feature")
            selected.append(words[0])
    require(set(journal.spans) == set(selected[1:]), "An extra stored name is outside the stacked feature history")
    return graph, journal, selected


def rename_bodies(partition, expected, labels):
    return _rename_owned(partition, expected, labels, _decode_body_names, (3, 4))


def _prefix(doc, body, pattern, mirror=None):
    stock, pad, outline, pocket, actual_pattern = body.Group[:5]
    rows = set(_default_tree_rows(doc, body))
    require([o for o in doc.RootObjects if o.Name not in rows] == [body] and body.Placement.isIdentity()
            and pattern == actual_pattern and pad.BaseFeature is None and pocket.BaseFeature == pad
            and pattern.BaseFeature == pocket, "Keep the sketches, Pad, Pocket and pattern in a single Body")
    extra = {mirror.Name: {"Originals", "GeometryPattern", "MirrorPlane"}} if mirror is not None else None
    for feat, sk in ((pad, stock), (pocket, outline)):
        corner._check_feature(feat, sk, permitted_properties=extra)
        require(feat.SideType == "Two sides" and not feat.Suppressed and not feat.Label2,
                "Use two-sided Pad and Pocket features")
    first, second = corner._profile(stock), corner._profile(outline)
    measures = (first.width.value_mm, first.height.value_mm, second.width.value_mm, second.height.value_mm,
                pad.Length.Value, pad.Length2.Value, pocket.Length.Value, pocket.Length2.Value)
    require(all(corner._close(a, b) for a,b in zip(measures, (40.,40.,10.,10.,15.,15.,5.,12.))),
            "This pattern Mirror layout expects 40 × 40 stock, a 10 × 10 Pocket and two-sided depths of 15/15 and 5/12 mm")
    linear.check_pattern_options(pattern)
    owner, sub = pattern.Direction
    require(owner == pad, "Select the original horizontal upper back edge of the Pad")
    edge, reverse = linear._axis_index(pad)
    count = pattern.Occurrences
    require(count in _CANONICAL and pattern.Mode in ("Spacing", "Extent") and list(sub) == [edge]
            and pattern.Reversed == reverse and not pattern.ExpressionEngine and not pattern.Suppressed
            and pattern.Occurrences2 == 1 and list(pattern.Originals) == [pocket] and pattern.Placement.isIdentity()
            and all(abs(float(v)+1.) < 1e-8 for v in pattern.Spacings), "Use an equally spaced pattern of the Pocket along positive X")
    pitch = pattern.Offset.Value if pattern.Mode == "Spacing" else pattern.Length.Value / (count - 1)
    from .native_corner_pattern_pitch_geometry import pitch_m
    pitch_m(count, pitch)
    return first, second, count, pitch


def eligible_for_panel(doc, body, pattern, plane, mirror=None):
    """Qualify the existing FCStd model before the GUI replaces stock FreeCAD's Mirror."""
    if (doc.Meta.get("FreeWorksSourceKind") or plane not in body.Origin.OriginFeatures
            or getattr(plane, "Role", "") != "XY_Plane" or not plane.Placement.isIdentity()):
        return False
    group = list(body.Group)
    if (tuple(o.TypeId for o in group[:5]) != _STACK[:5] or group[4] != pattern
            or (group != group[:5] and (len(group) < 6 or group[5] != mirror or not is_pattern_mirror(mirror)))
            or (mirror is None and body.Tip != pattern)):
        return False
    try:
        _prefix(doc, body, pattern, mirror)
    except (ValueError, RuntimeError):
        return False
    return True


def _definition(doc, body):
    stock, pad, outline, pocket, pattern = body.Group[:5]
    mirror = body.Tip if is_pattern_mirror(body.Tip) else None
    originals = []
    if mirror:
        require(mirror.BaseFeature == pattern, "Keep the original pattern as the Mirror's base")
        plane, subs = mirror.MirrorPlane
        originals = list(mirror.Originals)
        require(plane in body.Origin.OriginFeatures and getattr(plane, "Role", "") == "XY_Plane"
                and plane.Placement.isIdentity() and not any(subs) and not mirror.GeometryPattern
                and mirror.Placement.isIdentity() and not mirror.ExpressionEngine and not mirror.Label2
                and originals in ([pattern], [pattern, pocket]), "Mirror the pattern about the Body's XY plane")
    first, second, count, pitch = _prefix(doc, body, pattern, mirror)
    labels = dict(names.STANDARD)
    labels.update(zip(names.FEATURES, (stock.Label, pad.Label, outline.Label, pocket.Label)))
    for key, dim, fallback in ((27,first.width,"D1"), (28,first.height,"D2"),
                               (36,second.width,"D1"), (37,second.height,"D2")):
        labels[key] = dim.name or fallback
    names._names([o.Label for o in body.Group] + ["Front Plane", "Right Plane", "Top Plane"])
    for fields in names.DIMENSIONS.values():
        names._names([labels[k] for k in fields])
    return labels, pattern.Label, mirror.Label if mirror else None, count, pitch, [51, 44][:len(originals)]


def build(leaf, labels, pat_label, mirror_label, count, pitch, ids):
    pat_old, old_pitch = _CANONICAL[count]
    mirror_old = "Mirrored pattern"
    pattern_data = _pattern_streams(count)
    data = _append(pattern_data, ids, leaf) if mirror_label else names.model_leaf(pattern_data, leaf)
    if abs(pitch-old_pitch) > 1e-10:
        if mirror_label:
            from .native_corner_pattern_pitch_records import rewrite_records
            from .native_stacked_pattern_pitch import rewrite_partition
            data.update(rewrite_records(data, label=pat_old, count=count, before_mm=old_pitch,
                                        after_mm=pitch, following_mirror=True))
            data[PARTITION] = rewrite_partition(data[PARTITION], old_pitch, pitch, count=count, mirror_name=mirror_old)
        else:
            from .native_corner_pattern_pitch import changes
            data.update(changes(data, pat_old, count, old_pitch, pitch))
    before = (pat_old, names.FEATURES[44], names.FEATURES[34])
    after = (pat_label, labels[44], labels[34])
    if mirror_label:
        before, after = (mirror_old, *before), (mirror_label, *after)
        _rename(data, mirror_old, mirror_label, 52, active_slot=104)
    data[PARTITION] = rename_bodies(data[PARTITION], before, after)
    if pat_label != pat_old:
        for key, prefix in ((HISTORY, b"moLPattern_c" + b"\x04\x80"), (MODEL_HEADER, pack("<I", 51))):
            data[key] = _replace_record(data[key], prefix + _wide(pat_old), prefix + _wide(pat_label))
        data["Header2"] = data[MODEL_HEADER]
        prefix = b'id="51" Name="'
        data[KEYWORDS] = _replace_record(data[KEYWORDS], prefix+_xml(pat_old)+b'"', prefix+_xml(pat_label)+b'"')
        data[PMI] = linear._rename_annotations(data[PMI], pat_label, pat_old)
        if not mirror_label:
            from .native_grid_labels import DOCUMENT_CONTENTS
            slot = pack("<I", 103)
            data[DOCUMENT_CONTENTS] = _replace_record(data[DOCUMENT_CONTENTS], slot+_wide(pat_old), slot+_wide(pat_label))
    data = names.relabel(data, names.name_records(data[HISTORY]), labels, mirrored=True,
                         rewrite_captions=linear.rewrite_captions)
    codec = _encoders()
    creation, revision = unpack_from("<II", data["ModelStamps"])
    index = fromstring(codec["index"]["generate_index"](leaf, revision=revision))
    index.find("./{*}swHeader/{*}swFile").set("swCreationTime", str(creation))
    data["swXmlContents/Features"] = tostring(index, encoding="utf-8", xml_declaration=True)
    data.update(_envelope(codec))
    return codec["build"](dict(sorted(data.items())))


def source_definition(archive, feature):
    rows = names.name_records(archive.streams[HISTORY].expanded)
    labels = {key: row.value for key, row in rows.items()}
    return labels, feature["name"], None, feature["D1TotalInstances"], feature["D1Spacing"], []


def matches_first_pattern(raw, archive, feature):
    """Exact before-image check before re-authoring any existing document."""
    if len(archive.streams) != 18 or "ModelStamps" not in archive.streams or "docProps/core.xml" in archive.streams:
        return False
    try:
        index = fromstring(archive.streams["swXmlContents/Features"].expanded)
        leaf = index.find("./{*}swHeader/{*}swFile").get("swPath")
        if not leaf or PureWindowsPath(leaf).name != leaf:
            return False
        return raw == build(leaf, *source_definition(archive, feature))
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def publish(body, target, spec, same_solid):
    _, _, mirror_label, count, pitch, ids = spec
    with target.open("xb") as output:
        output.write(build(target.name, *spec))
    tree = read_tree(str(target))
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    pattern = features[-2 if mirror_label else -1]
    require(not tree["errors"] and [f["name"] for f in features] == [o.Label for o in body.Group if o.TypeId != "PartDesign::Plane"]
            and (not mirror_label or features[-1].get("source_ids") == ids and features[-1].get("plane") == "Front Plane")
            and pattern.get("kind") == "native_corner_linear_pattern"
            and pattern.get("D1TotalInstances") == count and abs(pattern["D1Spacing"]-pitch) < 1e-8
            and same_solid(body, target), "The saved native feature tree or body differs from the authored part")


def write(doc, body, target, same_solid):
    _check_leaf(target.name)
    publish(body, target, _definition(doc, body), same_solid)

