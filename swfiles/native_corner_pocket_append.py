# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add an origin-anchored two-sided rectangular Pocket to the measured native stock."""
from base64 import b64decode
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from struct import unpack_from
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import escape
import zlib

from . import native_corner_pocket as pocket_writer, native_corner_pocket_author as author
from . import native_corner_pocket_labels as naming
from .native_archive_cache import omit_display
from .native_body_position import codecs, require
from .native_cylinder_2022_parasolid import split_partition
from .native_grid_labels import MODEL_HEADER, _wide
from .native_loft_author import TRIAL, _check_leaf, _encoders
from .native_patterned_cut_radius_rollback import frame
from .native_ujoint_bundle import _model_state
from .sldtree import read_tree

MARKER = "FreeWorksAppendCornerPocket"
_STATE = MARKER + "State"
_INDEX = "swXmlContents/Features"
_RESOURCE = "linked-pad-pocket-2024.bin"
_SHA = "38768de10550212718169e6a65419c843253057f56ded25ac2821582c5280b11"


@lru_cache(maxsize=1)
def _records():
    payload = (TRIAL / _RESOURCE).read_bytes()
    require(sha256(payload).hexdigest() == _SHA, "The bundled native Pocket insert records changed")
    return json.loads(zlib.decompress(payload))


def _patch(data, record):
    before, after, instructions = record
    require(sha256(data).hexdigest() == before, "The source part has an unmeasured native record")
    result = b"".join(b64decode(op) if isinstance(op, str) else data[op[0]:op[0] + op[1]]
                      for op in instructions)
    require(sha256(result).hexdigest() == after, "The edited record differs from its native control")
    return result


def _owned_changes(streams, records=None):
    creator_names = {e.text for e in fromstring(streams["docProps/core.xml"]).iter()
                     if e.tag.rsplit("}", 1)[-1] in ("creator", "lastModifiedBy") and e.text}
    header = streams[MODEL_HEADER]
    names = {name for name in creator_names if len(name.encode("utf-16-le")) <= 256
             and header.count(_wide(name)) == 1}
    require(streams["Header2"] == header and len(names) == 1, "The source part has unmeasured author records")
    creator, = names
    normalized = {**streams, MODEL_HEADER: header.replace(_wide(creator), _wide("FreeWorks"))}
    changes = record_changes(normalized, _records() if records is None else records)
    updated = changes[MODEL_HEADER]
    require(updated.count(_wide("FreeWorks")) == 1, "The new model header has an ambiguous author")
    changes["Header2"] = changes[MODEL_HEADER] = updated.replace(_wide("FreeWorks"), _wide(creator))
    return changes


def record_changes(streams, records):
    changes = {}
    for name, blocks in records.items():
        data = streams[name]
        if name.endswith("Partition"):
            rebuilt = []
            for record in blocks:
                block, data = split_partition(data)
                rebuilt.append(frame(_patch(block, record)))
            require(not data, "The source part has another unmeasured geometry or rollback frame")
            updated = b"".join(rebuilt)
        else:
            record, = blocks
            updated = _patch(data, record)
        changes[name] = updated
    changes["Header2"] = changes[MODEL_HEADER]
    return changes


def _index(data, leaf, old_stamp, new_stamp):
    root = fromstring(data)
    external, = root.findall("./{*}swExtFeatureList")
    require(external.get("swObjCount") == "0" and not len(external),
            "The source Pad has external features")
    f, = root.findall("./{*}swHeader/{*}swFile")
    m, = root.findall("./{*}swModelList/{*}swModel")
    c, = root.findall("./{*}swConfigurationList/{*}swConfiguration")
    require(c.get("swName") == m.get("swConfigurationName") == "Default" and c.get("swID") == "0"
            and f.get("swDocType") == "PART" and f.get("swCreationTime") == str(unpack_from("<I", old_stamp)[0]),
            "The source Pad has an unsupported native configuration")
    def attribute(key, value):
        return (key + '="' + escape(value, {'"': '&quot;'}) + '"').encode("utf-8")

    for key, previous, replacement in (
            ("swPath", f.get("swPath"), leaf), ("swName", m.get("swName"), Path(leaf).stem),
            ("swLastModifiedStamp", str(unpack_from("<I", old_stamp, 4)[0]), str(unpack_from("<I", new_stamp, 4)[0])),
            ("swReference", c.get("swReference"), m.get("swName"))):
        old = attribute(key, previous)
        require(data.count(old) == 1, "The source model index has ambiguous file ownership")
        data = data.replace(old, attribute(key, replacement))
    return data


def _model_state_without_additions(doc, body, omitted=()):
    allowed = {body.Name: {"Shape", "Tip", "Group"}}
    for obj in body.Group:
        if obj.TypeId in ("PartDesign::Plane", "Sketcher::SketchObject"):
            allowed[obj.Name] = {"Shape"}
        elif obj.TypeId == "PartDesign::Pad":
            # FreeCAD hides the former tip when the new Pocket takes over.
            allowed[obj.Name] = {"Shape", "AddSubShape", "Visibility"}
    return _model_state(doc, editable_properties=allowed, omitted_objects=omitted, stable_body_link=True,
                        stable_planar_attacher=True)


def remember(doc, body, path, tree):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if (tree.get("errors") or [f.get("type") for f in features] != ["ProfileFeature", "Extrusion"]
            or [f["name"] for f in features] != list(naming.FEATURES.values())[:2]
            or not body.Tip or body.Tip.TypeId != "PartDesign::Pad" or not features[1].get("both_directions")):
        return
    raw = Path(path).read_bytes()
    try:
        streams = codecs()[0]["parse_archive"](raw).streams
        # The first gate is intentionally cheap. Each modified native stream
        # and both restored geometry frames are verified again at Save As.
        digest = sha256(streams[pocket_writer.HISTORY].expanded).hexdigest()
        if digest != _records()[pocket_writer.HISTORY][0][0]:
            return
    except (ValueError, KeyError, OSError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(raw).hexdigest(), _STATE: _model_state_without_additions(doc, body)}


def candidate(doc, body):
    return bool(doc.Meta.get(MARKER) and body.Tip and body.Tip.TypeId == "PartDesign::Pocket")


def write(doc, body, source, staged, same_solid):
    _check_leaf(staged.name)
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], "The original native stock changed after Open")
    group = list(body.Group)
    require(list(doc.RootObjects) == [body] and len(group) == 7
            and [o.TypeId for o in group[:3]] == ["PartDesign::Plane"] * 3
            and tuple(o.TypeId for o in group[3:]) == author.STACK,
            "Add exactly one rectangle sketch and Pocket to the original stock")
    stock, pad, profile, pocket = group[3:]
    require(pad.Profile[0] == stock and pocket.BaseFeature == pad and body.Tip == pocket
            and pocket.SideType == "Two sides" and profile.getParentGeoFeatureGroup() == body
            and not pocket.Suppressed and not profile.ExternalGeometry and body.Placement.isIdentity()
            and _model_state_without_additions(doc, body, (profile.Name, pocket.Name)) == doc.Meta[_STATE],
            "Keep the original stock, its references and the other document properties")
    for obj in (profile, pocket):
        require(all(21 not in obj.getPropertyStatus(p) or "Transient" in obj.getTypeOfProperty(p)
                    for p in obj.PropertiesList), "The added Pocket contains unsupported custom properties")
    author._check_feature(pocket, profile)
    dims = author._profile(profile)
    depths = (pocket.Length.Value, pocket.Length2.Value)
    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    streams = {k: v.expanded for k, v in archive.streams.items()}
    changes = _owned_changes(streams)
    labels = dict(zip(naming.FEATURES, [o.Label for o in group[3:]], strict=True))
    naming.apply_labels(changes, labels, {36: dims.width.name or "D1", 37: dims.height.name or "D2"},
                        _encoders()["index"]["xml_stream"])
    changes["Header2"] = changes[MODEL_HEADER]
    changes[_INDEX] = _index(streams[_INDEX], staged.name, streams["ModelStamps"], changes["ModelStamps"])
    payload = omit_display(codec, codec["parse_archive"](codec["rewrite_archive"](archive, changes, relocate=True)))
    definition = dict(name=pocket.Label, both_directions=True, reverse=False)
    payload = pocket_writer._rewrite(payload, definition, *depths)
    sizes = (40., 40., dims.width.value_mm, dims.height.value_mm)
    if sizes != (40., 40., 10., 10.):
        from .native_corner_pocket_resize import resize_archive
        payload = resize_archive(payload, before_mm=(40., 40., 10., 10.), after_mm=sizes, cut_depths_mm=depths)
    with staged.open("xb") as output:
        output.write(payload)
    tree = read_tree(str(staged))
    cut = pocket_writer._candidate(tree)
    require(cut and cut["name"] == pocket.Label and author._close(cut["depth"], depths[0])
            and author._close(cut["depth2"], depths[1]) and same_solid(body, staged),
            "The staged native Pocket differs from the edited part")
