# SPDX-License-Identifier: LGPL-2.1-or-later
"""Append or relabel the native Front Plane mirror of an origin-anchored Pocket."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
import zlib

from .native_archive_cache import omit_display
from .native_body_position import HISTORY, KEYWORDS, PARTITION, codecs, require
from . import native_corner_mirror_labels as named
from . import native_corner_pocket_sketch as sketch_edit
from .native_corner_pattern_append import _state as ancestor_state
from .native_corner_pocket_append import _index, _owned_changes
from .native_corner_pocket_labels import _names
from .native_grid_labels import DOCUMENT_CONTENTS, MODEL_HEADER, _replace_record, _wide, _xml
from .native_loft_author import TRIAL, _check_leaf
from .native_ujoint_bundle import _model_state
from .sldtree import read_tree
from .sldtree.archive import read_names

MARKER = "FreeWorksNativeCornerMirror"
_STATE = MARKER + "State"
_DEPTH_STATE = MARKER + "DepthState"
_XY_STATE = MARKER + "SketchState"
_ROOT_TYPES = ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut"]
_LABEL = "Reflected pocket"
_WITNESS_DEPTHS = (7.25, 10.375)
_DIGEST = "57c121f348669f3557c9da21a6c01c6ba9646a1e0263d0787c151c59d1b3afe5"
_SOURCE_HISTORIES = {
    "d7c785a65d94f28e6057b379c75ca37386dcb905a96f1536dcc0340d21cf16b5",
    "491d466add623559e0f819fa346596dcb2f7c13f98c814903108d500854b57bd",
    "f86de8405c694338348923115fafe19afa444a893e150c5788987461f89794ce",
}


@lru_cache(maxsize=1)
def _records():
    data = (TRIAL / "corner-pocket-mirror-insert-2024.bin").read_bytes()
    require(sha256(data).hexdigest() == _DIGEST, "The bundled native Mirror records changed")
    records = json.loads(zlib.decompress(data))
    require(records.keys() == _SOURCE_HISTORIES, "The native Mirror insertion index changed")
    return records


def _mirror_state(doc, body, *, editable_depths=False, sketch_normalizers=None):
    allowed = {body.Name: {"Shape"}, body.Tip.Name: {"Label", "Shape", "AddSubShape"}}
    for obj in body.Group:
        if obj != body.Tip:
            allowed[obj.Name] = {"Shape", "AddSubShape"}
    if editable_depths:
        allowed[body.Tip.BaseFeature.Name].update(("Length", "Length2"))
    return _model_state(doc, editable_properties=allowed, property_normalizers=sketch_normalizers,
                        stable_body_link=True, stable_planar_attacher=True)


def _remember_sketch(doc, body, tree, metadata):
    original = sketch_edit.source_dimensions(tree)
    if original:
        try:
            _, normalizers = sketch_edit.inspect(body, original, pocket=body.Tip.BaseFeature)
            metadata[_XY_STATE] = _mirror_state(doc, body, editable_depths=True, sketch_normalizers=normalizers)
        except (ValueError, KeyError, IndexError, AttributeError):
            pass


def remember(doc, body, path, tree):
    if tree.get("errors") or body.Tip is None:
        return
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if not features:
        return
    existing = features[-1].get("kind") == "native_corner_pocket_mirror"
    if not existing and [f["type"] for f in features] != _ROOT_TYPES:
        return
    if existing and body.Tip.TypeId != "PartDesign::Mirrored":
        return
    raw = Path(path).read_bytes()
    if not existing:
        archive = codecs()[0]["parse_archive"](raw)
        history = archive.streams[HISTORY].expanded
        if (sha256(history).hexdigest() not in _SOURCE_HISTORIES and not named.recognizes(history)
                and not _adjustable_source(archive, features)):
            return
    state = _mirror_state(doc, body) if existing else ancestor_state(doc, body)
    metadata = {**doc.Meta, MARKER: sha256(raw).hexdigest(), _STATE: state}
    if existing:
        metadata[_DEPTH_STATE] = _mirror_state(doc, body, editable_depths=True)
        _remember_sketch(doc, body, tree, metadata)
    doc.Meta = metadata


def _rename(streams, old, label, feature_id, *, active_slot=103):
    if old == label:
        return
    a, b = _wide(old), _wide(label)
    history = streams[HISTORY]
    tag = b"moMirrorPattern_c"
    matches = [row.offset for row in read_names(history)
               if row.value == old and row.object_id == feature_id
               and history[row.offset - len(tag):row.offset] == tag]
    require(len(matches) == 1, "The native Mirror name is missing or ambiguous")
    offset = matches[0]
    for key, prefix in ((HISTORY, tag + history[offset:offset + 2]),
                        (MODEL_HEADER, pack("<I", feature_id)), (DOCUMENT_CONTENTS, pack("<I", active_slot))):
        streams[key] = _replace_record(streams[key], prefix + a, prefix + b)
    prefix = b'id="' + str(feature_id).encode() + b'" Name="'
    streams[KEYWORDS] = _replace_record(streams[KEYWORDS], prefix + _xml(old) + b'"', prefix + _xml(label) + b'"')
    streams["Header2"] = streams[MODEL_HEADER]


def _defaults(mirror):
    require(not mirror.Suppressed and not mirror.ExpressionEngine and mirror.TransformMode == "Features"
            and mirror.Placement.isIdentity() and mirror.Refine and mirror.FuzzyTolerance in (-1, 0),
            "Use a feature Mirror with its default placement and modeling options")


def _body_names(streams, changes, expected, names):
    from .native_mirror_body_names import rename_partition

    partition = changes[PARTITION] if PARTITION in changes else streams[PARTITION]
    changes[PARTITION] = rename_partition(partition, expected=expected, names=names)


def _adjustable_source(archive, features):
    if "ModelStamps" in archive.streams or [f["type"] for f in features] != _ROOT_TYPES:
        return False
    stock, pad, outline, pocket = features
    return (pad.get("depth") == pad.get("depth2") == 15. and pocket.get("end") == "blind"
            and pocket.get("both_directions") and not pocket.get("reverse")
            and 0 < pocket["depth"] < pocket["depth2"] < 15.
            and [d.get("system_value") for d in stock.get("dimensions", ())] == [.04, .04]
            and [d.get("system_value") for d in outline.get("dimensions", ())] == [.01, .01])


def _insert_named(archive, streams, features, leaf):
    pocket = features[-1]
    depths = (pocket.get("depth"), pocket.get("depth2"))
    if depths == _WITNESS_DEPTHS or not _adjustable_source(archive, features):
        return named.insert(streams, leaf)

    from .native_corner_mirror_depth import rewrite_depths
    from .native_corner_pocket import _rewrite
    from .native_corner_pocket_author import prepare_geometry_edit, name_authored_bodies

    # Match a measured native insertion with both Pocket floors at their witness
    # positions. Then move those floors in their new five-state history.
    geometry, restore = prepare_geometry_edit(archive.data, (pocket["name"], features[1]["name"]))
    anchored = _rewrite(geometry, pocket, *_WITNESS_DEPTHS, original_xy=(40., 40., 10., 10.))
    if restore:
        anchored = name_authored_bodies(anchored, restore)
    witness = codecs()[0]["parse_archive"](anchored)
    source = {key: entry.expanded for key, entry in witness.streams.items()}
    changes = named.insert(source, leaf)
    witness_pocket = {**pocket, "depth": _WITNESS_DEPTHS[0], "depth2": _WITNESS_DEPTHS[1]}
    changes.update(rewrite_depths({**source, **changes}, pocket=witness_pocket,
                  new_mm=depths[0], second_mm=depths[1],
                  body_names=(_LABEL, named.FEATURES[44], named.FEATURES[34])))
    return changes


def _edit_existing(doc, body, tree, streams, features):
    if _mirror_state(doc, body) == doc.Meta[_STATE]:
        return {}
    pocket = features[-2]
    seed = body.Tip.BaseFeature
    if _mirror_state(doc, body, editable_depths=True) == doc.Meta.get(_DEPTH_STATE):
        from .native_corner_mirror_depth import rewrite_depths
        try:
            return rewrite_depths(streams, pocket=pocket, new_mm=seed.Length.Value, second_mm=seed.Length2.Value,
                                  body_names=(features[-1]["name"], pocket["name"], features[1]["name"]))
        except ValueError:
            # A resized original sketch has its own stricter, XY-normalized
            # source witness. Check that complete layout before changing Z.
            if _XY_STATE not in doc.Meta:
                raise
    original = sketch_edit.source_dimensions(tree)
    require(_XY_STATE in doc.Meta and len(original) == 4,
            "This native Mirror does not have four verified driving sketch dimensions")
    sizes, normalizers = sketch_edit.inspect(body, original, pocket=seed)
    require(_mirror_state(doc, body, editable_depths=True, sketch_normalizers=normalizers) == doc.Meta[_XY_STATE],
            "Keep the original Mirror, Pocket, Pad, sketch constraints and attachments")
    depths = (pocket["depth"], pocket["depth2"])
    from .native_corner_mirror_xy import rewrite_streams
    return rewrite_streams(streams, before_mm=tuple(d["system_value"] * 1000 for d in original),
                           after_mm=sizes, cut_depths_mm=depths, pocket=pocket,
                           after_cut_depths_mm=(seed.Length.Value, seed.Length2.Value))


def write(doc, body, source, target, same_solid):
    _check_leaf(target.name)
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], "The native source changed after opening it")
    tree = read_tree(str(source))
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    existing = features[-1].get("kind") == "native_corner_pocket_mirror"
    ancestors = features[:-1] if existing else features
    mirror = body.Tip
    _names([o["name"] for o in ancestors] + [o.Label for o in body.Group if o.TypeId == "PartDesign::Plane"] + [mirror.Label])
    seed = mirror.BaseFeature
    datum, subs = mirror.MirrorPlane
    require(seed is not None and list(mirror.Originals) == [seed] and seed.TypeId == "PartDesign::Pocket"
            and seed.Label == ancestors[-1]["name"] and datum in body.Group and datum.TypeId == "PartDesign::Plane"
            and datum.Label == ancestors[0]["parents"][0] and all(not sub for sub in subs),
            "Mirror the original Pocket about its existing Front Plane")
    mode = bool(getattr(mirror, "GeometryPattern", False))
    _defaults(mirror)
    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    streams = {k: s.expanded for k, s in archive.streams.items()}
    if existing:
        require(mode == features[-1]["geometry_pattern"], "Keep the original Mirror geometry-pattern setting")
        changes = {k: streams[k] for k in (KEYWORDS, MODEL_HEADER, HISTORY, DOCUMENT_CONTENTS)}
        changes.update(_edit_existing(doc, body, tree, streams, features))
        original = features[-1]["name"]
    else:
        require(ancestor_state(doc, body, (mirror.Name,)) == doc.Meta[_STATE] and not mirror.Label2
                and all(key == "GeometryPattern" or 21 not in mirror.getPropertyStatus(key)
                        or "Transient" in mirror.getTypeOfProperty(key) for key in mirror.PropertiesList),
                "Keep the original stock, Pocket and their sketches unchanged when adding the Mirror")
        key = sha256(streams[HISTORY]).hexdigest()
        if key in _SOURCE_HISTORIES and "ModelStamps" in streams:
            records = _records()[key]
            require(str(int(mode)) in records, "The geometry-pattern option is unavailable for this source record layout")
            changes = _owned_changes(streams, records[str(int(mode))])
        else:
            require(not mode, "This named Pocket layout supports a feature Mirror")
            changes = _insert_named(archive, streams, ancestors, target.name)
        original = _LABEL
    # The insert payloads allocate 45. A reopened feature carries its own native ID.
    _rename(changes, original, mirror.Label, features[-1]["source_id"] if existing else 45)
    names = (mirror.Label, ancestors[-1]["name"], ancestors[1]["name"])
    if existing and original != mirror.Label:
        _body_names(streams, changes, (original, *names[1:]), names)
    elif not existing:
        _body_names(streams, changes, (_LABEL, named.FEATURES[44], named.FEATURES[34]), names)
    _finish(archive, streams, changes, target, body, datum.Label, same_solid)
    require(source.read_bytes() == raw, "The native source changed while saving the Mirror")
    metadata = {MARKER: sha256(target.read_bytes()).hexdigest(), _STATE: _mirror_state(doc, body),
                _DEPTH_STATE: _mirror_state(doc, body, editable_depths=True)}
    _remember_sketch(doc, body, tree, metadata)
    return metadata


def _finish(archive, streams, changes, target, body, plane_name, same_solid):
    codec = codecs()[0]
    mirror = body.Tip
    original_stamp = named.document_stamp(streams)
    changes["swXmlContents/Features"] = _index(streams["swXmlContents/Features"], target.name,
                original_stamp, changes.get("ModelStamps", original_stamp))
    if "ModelStamps" not in streams:
        changes.pop("ModelStamps", None)
    result = codec["rewrite_archive"](archive, changes, relocate=True)
    with target.open("xb") as out:
        out.write(omit_display(codec, codec["parse_archive"](result)))
    after = read_tree(str(target))
    last = after["features"][-1]
    require(not after["errors"] and last.get("kind") == "native_corner_pocket_mirror" and last["name"] == mirror.Label
            and last["parents"] == [mirror.BaseFeature.Label, plane_name]
            and last["geometry_pattern"] == bool(getattr(mirror, "GeometryPattern", False))
            and same_solid(body, target), "The staged Mirror definition or solid differs from the edited model")


def fresh_candidate(doc):
    from .native_corner_pocket_author import STACK
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    roots = list(doc.RootObjects)
    return (len(roots) == 1 and roots[0].TypeId == "PartDesign::Body"
            and tuple(o.TypeId for o in roots[0].Group) == (*STACK, "PartDesign::Mirrored"))


def write_fresh(doc, body, target, same_solid):
    from . import native_corner_pocket_author

    _check_leaf(target.name)
    mirror = body.Tip
    require(mirror == body.Group[-1] and list(mirror.Originals) == [body.Group[-2]],
            "Select the original Pocket as the Mirror seed")
    _defaults(mirror)
    plane, subs = mirror.MirrorPlane
    require(plane in body.Origin.OriginFeatures and getattr(plane, "Role", "") == "XY_Plane"
            and plane.Placement.isIdentity() and all(not sub for sub in subs)
            and not getattr(mirror, "GeometryPattern", False) and not mirror.Label2,
            "Select the Body's XY plane for this Pocket Mirror")
    _names([o.Label for o in body.Group] + ["Front Plane", "Top Plane", "Right Plane"])
    # Validate the exact same four-feature prefix as a normal standalone Pocket save.
    # The open FreeCAD document stays intact throughout the operation.
    with TemporaryDirectory(dir=target.parent) as directory:
        prefix = Path(directory) / target.name
        native_corner_pocket_author.write(doc, body, prefix, same_solid, through_pocket=mirror.BaseFeature)
        archive = codecs()[0]["parse_archive"](prefix.read_bytes())
        features = [f for f in read_tree(str(prefix))["features"] if f.get("kind") != "plane"]
    streams = {key: entry.expanded for key, entry in archive.streams.items()}
    changes = _insert_named(archive, streams, features, target.name)
    _rename(changes, _LABEL, mirror.Label, 45)
    names = (mirror.Label, mirror.BaseFeature.Label, body.Group[1].Label)
    _body_names(streams, changes, (_LABEL, named.FEATURES[44], named.FEATURES[34]), names)
    _finish(archive, streams, changes, target, body, "Front Plane", same_solid)

