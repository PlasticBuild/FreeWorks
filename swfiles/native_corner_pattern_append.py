# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve native ancestry when adding a measured one-direction Pocket pattern."""
from functools import lru_cache
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from struct import pack, pack_into, unpack_from
import zlib

from .native_archive_cache import omit_display
from . import native_corner_pattern_edit as edit
from .native_body_position import HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_pocket_append import _index, _owned_changes
from .native_corner_pocket_labels import FEATURES, _names
from .native_counterbore_pmi import PMI
from .native_grid_labels import DOCUMENT_CONTENTS, MODEL_HEADER, _msgpack, _replace_record, _wide, _xml
from .native_loft_author import TRIAL, _check_leaf
from .native_patterned_pmi import PAGE_SIZE, _database, _hash, read_hash_rows
from .native_ujoint_bundle import _model_state

MARKER = "FreeWorksAppendCornerLinearPattern"
_STATE = MARKER + "State"
_ORIGINAL = "Notch array"
_DATA = "corner-pocket-linear-insert-2024.bin"
_DIGEST = "adb242eff4d46a91bb2d8b4cee7aa77d740fc405d2459d292dfbbfc2b2c1c63a"
_STEPS = ((2,15), (2,19), (3,12), (3,14))
_ROOT_TYPES = ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut"]
_INSERT_EDGE = "ac8b55320a4398527b43576e85852a353aaf4efecc014b3d67767baa93cd7aa3"
_EDIT_EDGE = "1aec492d30aec5846863a9709c99a9fd8d8fd2b44c30217038053c409788f12c"
_AUTHORED_RESAVE_EDGE = "c99b41873a999205173aa174ca1b7ad63979504e4957ed8ca4543a076b25779e"


@lru_cache(maxsize=1)
def _records():
    content = (TRIAL / _DATA).read_bytes()
    require(sha256(content).hexdigest() == _DIGEST, "The packaged linear-pattern records changed")
    return json.loads(zlib.decompress(content))


def _state(doc, body, omitted=()):
    editable = {body.Name: {"Shape", "Tip", "Group"}}
    for obj in body.Group:
        if obj.TypeId in ("PartDesign::Pad", "PartDesign::Pocket"):
            editable[obj.Name] = {"Shape", "AddSubShape", "Visibility"}
        elif obj.TypeId in ("PartDesign::Plane", "Sketcher::SketchObject"):
            editable[obj.Name] = {"Shape"}
    return _model_state(doc, editable_properties=editable, omitted_objects=omitted,
                        stable_body_link=True, stable_planar_attacher=True)


def remember(doc, body, path, tree):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if features and features[-1].get("kind") == "native_corner_linear_pattern" and not tree.get("errors"):
        raw = Path(path).read_bytes()
        history = codecs()[0]["parse_archive"](raw).streams[HISTORY].expanded
        doc.Meta = {**doc.Meta, MARKER: sha256(raw).hexdigest(), **edit.state(history, features[-1]),
                    _STATE: _state(doc, body, (body.Tip.Name,))}
        return
    if ([f["type"] for f in features] != _ROOT_TYPES or
            [f["name"] for f in features] != list(FEATURES.values()) or tree.get("errors")):
        return
    raw = Path(path).read_bytes()
    archive = codecs()[0]["parse_archive"](raw)
    expected = _records()["2,15"][HISTORY][0][0]
    if sha256(archive.streams[HISTORY].expanded).hexdigest() == expected:
        doc.Meta = {**doc.Meta, MARKER: sha256(raw).hexdigest(), _STATE: _state(doc, body)}


def candidate(doc, body):
    return bool(doc.Meta.get(MARKER) and body.Tip and body.Tip.TypeId == "PartDesign::LinearPattern")


def _axis_index(obj):
    matches = []
    for index, edge in enumerate(obj.Shape.Edges, 1):
        points = [vertex.Point for vertex in edge.Vertexes]
        if (len(points) == 2 and all(abs(v.y - 40.) < 1e-7 and abs(v.z - 15.) < 1e-7 for v in points)
                and abs(min(v.x for v in points)) < 1e-7 and abs(max(v.x for v in points) - 40.) < 1e-7
                and abs(edge.Length - 40.) < 1e-7):
            matches.append((f"Edge{index}", edge.Curve.Direction.x < 0.))
    require(len(matches) == 1, "The original stock's horizontal back edge could not be identified")
    return matches[0]


def _original_edge(payload):
    if len(payload) != 940:
        return False
    if sha256(payload[133:]).hexdigest() in (_INSERT_EDGE, _AUTHORED_RESAVE_EDGE):
        return True
    # Across three native edits only this handle pair changed order and one
    # reference sequence advanced by 24. All other selection bytes must agree.
    pair = tuple(unpack_from("<H", payload, offset)[0] for offset in (159, 167))
    sequence = unpack_from("<I", payload, 610)[0]
    if set(pair) != {58, 60} or sequence not in (56, 80, 104):
        return False
    reference = bytearray(payload)
    pack_into("<H", reference, 159, 60)
    pack_into("<H", reference, 167, 58)
    pack_into("<I", reference, 610, 56)
    return sha256(reference[133:]).hexdigest() == _EDIT_EDGE


def annotate(tree, history, names, scalars, partition):
    """Recognise the owned 2024 edge/seed selection before marking either sketch or feature."""
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if [f["type"] for f in features] != [*_ROOT_TYPES, "LPattern"]:
        return
    pattern = features[-1]
    if not 0 < len(pattern["name"].encode("utf-16-le")) <= 256:
        return
    rows = [n for n in names if n.object_id == 51 and n.value == pattern["name"]]
    ancestors = {n.object_id: n.value for n in names if n.object_id in FEATURES}
    if (len(rows) != 1 or list(ancestors.get(k) for k in FEATURES) != [f["name"] for f in features[:4]]
            or pattern.get("parents") != [ancestors[44], ancestors[34]]
            or pattern.get("D2TotalInstances") != 1 or not pattern.get("D1Spacing")):
        return
    start = rows[0].offset + 2 + len(_wide(pattern["name"]))
    # Compare the measured selection payload after its transient native revision fields.
    if not _original_edge(history[start:start+940]):
        return
    from .sldtree.named_rectangles import annotate as mark_rectangles
    # Native MFC writes four more class entries before the original sketch records.
    mark_rectangles({"features": features[:-1]}, history, names, scalars, partition, class_shift=4)
    stock, cut = (features[i].get("sketch", {}) for i in (0, 2))
    count, pitch = pattern.get("D1TotalInstances", 0), pattern["D1Spacing"]
    if (count in (2, 3) and 10 < pitch and (count - 1) * pitch + 10 < 40
            and all(sketch.get("rectangle_anchor", {}).get("kind") == "origin" and
                    len(sketch.get("dimensions", [])) == 2 and
                    all(isclose(d["system_value"], size, abs_tol=1e-10) for d in sketch["dimensions"])
                    for sketch, size in ((stock, .04), (cut, .01)))):
        pattern["kind"] = "native_corner_linear_pattern"
        planes = {f["name"] for f in tree["features"] if f.get("kind") == "plane"}
        for ancestor in (features[0], features[2]):
            parents = ancestor.get("parents", [])
            if len(parents) == 1 and parents[0] in planes:
                ancestor["sketch"]["native_plane_support"] = parents[0]


def rebuild(builder, feature, *, axis=_axis_index):
    pocket, pad = [builder.made[name] for name in feature["parents"]]
    index, reverse = axis(pad)
    item = builder.body.newObject("PartDesign::LinearPattern", "LinearPattern")
    item.Label = feature["name"]
    item.Originals = [pocket]
    item.Direction = (pad, [index])
    item.Reversed = reverse
    item.Mode = "Spacing"
    item.Offset = feature["D1Spacing"]
    item.Occurrences = feature["D1TotalInstances"]
    item.Spacings = [-1.] * (item.Occurrences - 1)
    item.Refine = True
    builder.body.Tip = item
    require(builder.recompute_ok(item), "The native one-direction pattern did not rebuild")
    pocket.Visibility = False
    builder.made[feature["name"]] = item
    builder.note(feature["name"], "rebuilt", kind="native edge-directed linear pattern")


def _rename_annotations(pmi, label, previous):
    captions = {b"\xa7cadText" + _msgpack(f"D{i}@{previous}"): b"\xa7cadText" + _msgpack(f"D{i}@{label}")
                for i in range(1, 7)}
    return rewrite_captions(pmi, captions)


def rewrite_captions(pmi, captions):
    if not captions:
        return pmi
    buckets = len(pmi) // PAGE_SIZE - 2
    directory = {
        1: pack(">IIQQQQI2Q", 0xfa782dcb, _hash(b"chm@symisc"), 0, 0, 1, 0, 1, 0, 2),
        2: pack(">IIQQQQI4Q", 0xfa782dcb, _hash(b"chm@symisc"), 0, 0, 2, 0, 2, 0, 2, 1, 3),
    }.get(buckets)
    require(directory is not None and len(pmi) % PAGE_SIZE == 0 and pmi[PAGE_SIZE:PAGE_SIZE+len(directory)] == directory,
            "The native pattern annotation directory is unsupported")
    prefix = _database(())[:2 * PAGE_SIZE]
    updated = bytearray(pmi[:2 * PAGE_SIZE])
    found = set()
    for bucket in range(buckets):
        start = (bucket + 2) * PAGE_SIZE
        rows = read_hash_rows(prefix + pmi[start:start+PAGE_SIZE])
        changed = []
        for key, value in rows:
            require(_hash(key) % buckets == bucket, "An annotation belongs to a different native bucket")
            matches = [original for original in captions if original in value]
            require(len(matches) <= 1, "An annotation contains multiple native dimension captions")
            if matches:
                original, = matches
                require(original not in found, "Duplicate native pattern annotation")
                value = _replace_record(value, original, captions[original])
                found.add(original)
            changed.append((key, value))
        updated.extend(_database(reversed(changed))[2*PAGE_SIZE:])
    require(found == captions.keys(), "Missing native pattern annotation")
    return bytes(updated)


def _rename(streams, label, previous=_ORIGINAL):
    if label == previous:
        return
    _names([*FEATURES.values(), label])
    original, renamed = _wide(previous), _wide(label)
    streams[HISTORY] = _replace_record(streams[HISTORY], original, renamed)
    for stream, owner in ((MODEL_HEADER, 51), (DOCUMENT_CONTENTS, 103)):
        prefix = pack("<I", owner)
        streams[stream] = _replace_record(streams[stream], prefix + original, prefix + renamed)
    streams[KEYWORDS] = _replace_record(streams[KEYWORDS], b'Name="' + _xml(previous) + b'"',
                                        b'Name="' + _xml(label) + b'"')
    streams[PMI] = _rename_annotations(streams[PMI], label, previous)


def check_pattern_options(pat):
    require(all(21 not in pat.getPropertyStatus(key) or "Transient" in pat.getTypeOfProperty(key)
                for key in pat.PropertiesList), "The added pattern contains unsupported custom properties")
    require(not pat.Label2 and pat.TransformMode == "Features" and not pat.Direction2 and not pat.Reversed2
            and pat.Refine and pat.FuzzyTolerance in (-1, 0) and list(pat.SpacingPattern) == [0.]
            and list(pat.SpacingPattern2) == [0.] and pat.Mode2 == "Extent" and pat.Length2.Value == 100.
            and pat.Offset2.Value == 10. and list(pat.Spacings2) in ([], [0.]),
            "Use a one-direction, equally spaced feature pattern with the default modeling options")


def write(doc, body, source, staged, same_solid):
    from .sldtree import read_tree
    _check_leaf(staged.name)
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], "The original native Pocket changed after Open")
    pat = body.Tip
    check_pattern_options(pat)
    ancestors = [o for o in body.Group if o.TypeId != "PartDesign::Plane"]
    require(len(ancestors) == 5 and ancestors[-1] == pat and list(doc.RootObjects) == [body]
            and [o.Label for o in ancestors[:-1]] == list(FEATURES.values())
            and not pat.Suppressed and len(pat.Originals) == 1 and pat.Originals[0] == ancestors[-2]
            and pat.BaseFeature == ancestors[-2] and pat.Occurrences2 == 1 and not pat.ExpressionEngine
            and _state(doc, body, (pat.Name,)) == doc.Meta[_STATE],
            "Keep the native source unchanged and pattern only the original Pocket")
    owner, sub = pat.Direction
    require(owner in (ancestors[1], ancestors[-2]), "Select the original horizontal upper back stock edge")
    index, reverse = _axis_index(owner)
    require(list(sub) == [index] and pat.Reversed == reverse and pat.Mode in ("Spacing","Extent"),
            "Use one positive X pattern along the upper back stock edge")
    n = pat.Occurrences
    pitch = pat.Offset.Value if pat.Mode == "Spacing" else pat.Length.Value / max(1, n - 1)
    require(all(abs(float(x) + 1.) < 1.e-8 for x in pat.Spacings) and pat.Placement.isIdentity(),
            "Keep the linear instances equally spaced with the default placement")
    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    streams = {key: stream.expanded for key,stream in archive.streams.items()}
    if edit.MARKER in doc.Meta:
        changes = edit.changes(streams, source, doc.Meta[edit.MARKER], doc.Meta[edit.NAME], pat.Label, n, pitch)
    else:
        from . import native_corner_pattern_pitch as continuous
        from .native_corner_pattern_pitch_geometry import pitch_m
        pitch_m(n, pitch)
        measured = [pair for pair in _STEPS if pair[0] == n]
        pair = next((pair for pair in measured if isclose(pair[1], pitch, rel_tol=0., abs_tol=1e-8)), measured[0])
        changes = _owned_changes(streams, _records()[f"{pair[0]},{pair[1]}"])
        if not isclose(pair[1], pitch, rel_tol=0., abs_tol=1e-8):
            changes.update(continuous.changes({**streams, **changes}, _ORIGINAL, n, pair[1], pitch))
        _rename(changes, pat.Label)
        changes["Header2"] = changes[MODEL_HEADER]
    from .native_corner_pattern_pitch_geometry import rename_body
    partition = changes.get(PARTITION, streams[PARTITION])
    native_name = edit.records().get(doc.Meta.get(edit.MARKER), {}).get("name")
    named = rename_body(partition, allowed={pat.Label, native_name, _ORIGINAL}, name=pat.Label)
    if named != partition:
        changes[PARTITION] = named
    key = "swXmlContents/Features"
    changes[key] = _index(streams[key], staged.name, streams["ModelStamps"], changes["ModelStamps"])
    payload = codec["rewrite_archive"](archive, changes, relocate=True)
    with staged.open("xb") as out:
        out.write(omit_display(codec,codec["parse_archive"](payload)))
    tree = read_tree(str(staged))
    f = tree["features"][-1]
    require(f.get("kind") == "native_corner_linear_pattern" and f["name"] == pat.Label and
            f["D1TotalInstances"] == n and isclose(f["D1Spacing"],pitch) and same_solid(body,staged),
            "The staged native pattern changed its shape or editable definition")
    return {MARKER: sha256(staged.read_bytes()).hexdigest(), **edit.state(changes.get(HISTORY, streams[HISTORY]), f),
            _STATE: _state(doc, body, (pat.Name,))}
