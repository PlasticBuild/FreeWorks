# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resave the native six-feature corner Pocket, linear pattern and Mirror."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import zlib

from .native_archive_cache import omit_display
from .native_body_position import HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_mirror import _rename
from .native_corner_mirror_labels import SELF, _model_handle, authors, model_leaf
from .native_corner_pocket_append import _index, record_changes
from .native_corner_pocket_journal import Journal, _NEW
from .native_corner_pocket_labels import _names
from .native_corner_replay_input import _keys, _name
from .native_cylinder_2022_parasolid import split_partition
from .native_grid_labels import DOCUMENT_CONTENTS, MODEL_HEADER
from .native_loft_author import TRIAL, _check_leaf
from .native_mirror_body_names import _attribute, set_active_name
from .native_patterned_cut_radius_rollback import frame
from .native_ujoint_bundle import _model_state
from .sldtree import read_tree
from .sldtree.corner_pattern_mirror import replace_originals
from .sw2fc import xt

MARKER = "FreeWorksNativePatternMirror"
_STATE = MARKER + "State"
_KIND = "native_corner_pattern_mirror"
_INSERT = MARKER + "Insert"
_START = {"d14914790d5aeb69436dd20a3bfb8a201429dd281a93f454a1cc7e1f1cb6a1ef",
          "4cf8f7cf2550b74ea72bc7d581795d4e4feb46492153ff3f9f5a498368f0c374"}


@lru_cache(maxsize=1)
def _records():
    packed = (TRIAL / "stacked-mirror-insert-2024.bin").read_bytes()
    require(sha256(packed).hexdigest() == "0e6d53c28a78e93a2899aae169c3c5285a32c4a836ef1367ad656f9676ddd04b",
            "The native patterned Mirror insertion records changed")
    records = json.loads(zlib.decompress(packed))
    require(records.keys() == _START, "Incorrect native patterned Mirror source index")
    return records


def _default_tree_rows(doc, body):
    """Ignore only the unmodified, display-only rows that FreeWorks creates in the GUI."""
    common = {"ExpressionEngine", "Label", "Label2", "Proxy", "Visibility"}
    for name, owner, fields in (
        ("Material", ("swstyle.material", "MaterialRow"), {"MaterialName", "MaterialUUID", "Density"}),
        ("SolidBodies", ("swstyle.multibody", "SolidBodiesFolder"), {"Count"}),
        ("SolidBody", ("swstyle.multibody", "SolidBodyRow"), {"Body", "Index", "SolidName", "Colour", "UseColour"}),
    ):
        obj = doc.getObject(name)
        proxy = type(getattr(obj, "Proxy", None))
        if (obj is None or obj.TypeId != "App::FeaturePython" or (proxy.__module__, proxy.__name__) != owner
                or set(obj.PropertiesList) != common | fields or obj.ExpressionEngine or obj.Label2
                or not obj.Visibility or obj.InList or obj.OutList):
            continue
        if name == "Material":
            default = (not obj.MaterialName and not obj.MaterialUUID and obj.Density == 0
                       and obj.Label == "Material <not specified>")
        elif name == "SolidBodies":
            default = obj.Count == 1 and obj.Label == "Solid Bodies(1)"
        else:
            # Python's colour tuple is RGBA on some stock FreeCAD builds and RGB on others.
            default = (obj.Body == body.Name and obj.Index == 0 and obj.SolidName == body.Tip.Label
                       and obj.Label == obj.SolidName + "\u200b" and not obj.UseColour
                       and tuple(obj.Colour)[:3] == (0., 0., 0.))
        if default:
            yield name


def _origin_axis(root):
    # The stock GUI hides the origin axes after model import.
    prop = root.find(".//Property[@name='Visibility']/Bool")
    if prop is not None:
        prop.set("value", "true")


def _body_touched(root):
    prop = root.find(".//_Property[@name='_GroupTouched'][@type='App::PropertyBool']")
    if prop is not None and "status" in prop.attrib:
        prop.set("status", str(int(prop.get("status")) & ~1))


def _state(doc, body, *, insertion=False, presentation=True, authored_pattern=False):
    mirror = body.Tip
    allowance = {body.Name: {"Shape"}, **{o.Name: {"Shape", "AddSubShape"} for o in body.Group}}
    if insertion:
        allowance[body.Name].update(("Group", "Tip"))
        from .native_pattern_mirror import is_pattern_mirror
        pattern = mirror.BaseFeature if is_pattern_mirror(mirror) else mirror
        allowance[pattern.Name].add("Visibility")
        if authored_pattern:
            allowance[pattern.Name].update(("Label", "Offset", "Length"))
        omitted = (mirror.Name,) if pattern != mirror else ()
    else:
        pattern = mirror.BaseFeature
        allowance[mirror.Name].update(("Label", "Originals"))
        allowance[pattern.Name].update(("Offset", "Length"))
        omitted = ()
    normalizers = {}
    if presentation:
        omitted += tuple(_default_tree_rows(doc, body))
        normalizers[body.Name] = _body_touched
        normalizers.update({obj.Name: _origin_axis for obj in body.Origin.OriginFeatures if obj.TypeId == "App::Line"})
    return _model_state(doc, editable_properties=allowance, omitted_objects=omitted, property_normalizers=normalizers,
                        stable_body_link=True, stable_planar_attacher=True)


def remember(doc, body, path, tree):
    feature = tree["features"][-1] if tree.get("features") else {}
    kind = feature.get("kind")
    from . import native_corner_two_direction_save as second
    tail = tree.get("features", [])
    pattern = tail[-2] if kind == _KIND and len(tail) >= 2 else feature
    if not tree.get("errors") and pattern.get("kind") == second.KIND:
        second.remember(doc, body, path, pattern)
        return
    if tree.get("errors") or kind not in (_KIND, "native_corner_linear_pattern"):
        return
    insertion = kind != _KIND
    if not insertion and (len(tree["features"]) < 2 or tree["features"][-2].get("kind") != "native_corner_linear_pattern"):
        return
    raw = Path(path).read_bytes()
    if insertion:
        archive = codecs()[0]["parse_archive"](raw)
        from . import native_pattern_mirror_author as author
        if author.matches_first_pattern(raw, archive, feature):
            doc.Meta = {**doc.Meta, MARKER: sha256(raw).hexdigest(), _INSERT: "2",
                        _STATE: _state(doc, body, insertion=True, authored_pattern=True)}
            return
        try:
            normalized, _ = _model_handle(archive.streams[HISTORY].expanded, SELF)
        except ValueError:
            return
        if sha256(normalized).hexdigest() not in _START:
            return
    doc.Meta = {**doc.Meta, MARKER: sha256(raw).hexdigest(), _STATE: _state(doc, body, insertion=insertion),
                _INSERT: str(int(insertion))}


def candidate(doc, body):
    from .native_pattern_mirror import PatternMirror
    return doc.Meta.get(_INSERT) != "1" or isinstance(getattr(body.Tip, "Proxy", None), PatternMirror)


def _append(streams, ids, leaf):
    src = model_leaf(streams, SELF)
    key = sha256(src[HISTORY]).hexdigest()
    require(key in _START, "The source pattern history differs from the measured native insertion")
    src[MODEL_HEADER], original_authors = authors(src[MODEL_HEADER])
    changes = record_changes(src, _records()[key]["Both" if ids == [51, 44] else "Array"])
    changes[MODEL_HEADER], _ = authors(changes[MODEL_HEADER], original_authors)
    changes["Header2"] = changes[MODEL_HEADER]
    return model_leaf({**streams, **changes}, leaf)


def _body_labels(graph, delta):
    journal = Journal(delta, _NEW, graph, expected_marks=6)
    names = []
    active_index = None
    for index, state in enumerate(journal.replay()):
        text = [n for n in state.values() if n.type == 98]
        bodies = [n for n in state.values() if n.type == 12]
        require(len(text) == len(bodies) == int(index < 4), "Unrecognized stacked Mirror body ownership")
        if text:
            _attribute(state, _keys(state), text[0], bodies[0])
            names.append(_name(text[0]))
            if index == 0:
                active_index = text[0].index
    return tuple(names), active_index


def rename_active(partition, expected, name):
    primary, tail = split_partition(partition)
    delta, rest = split_partition(tail)
    require(not rest, "Unexpected extra geometry data after the stacked Mirror")
    decode = codecs()[1]["decode"]
    model = decode(xt, primary)
    require(model.schema_name == _NEW and model.encode(xt) == primary, "Unknown native stacked Mirror encoding")
    original, index = _body_labels(model, delta)
    require(original == expected, "Native Mirror body names disagree with the original features")
    if name == original[0]:
        return partition
    set_active_name(model, index, expected=original[0], name=name)
    updated = model.encode(xt)
    require(_body_labels(decode(xt, updated), delta)[0] == (name, *original[1:]),
            "Renaming the Mirror affected earlier body names")
    return frame(updated) + tail


def _write_authored(doc, body, source, target, raw, same_solid):
    from . import native_pattern_mirror_author as author
    from .native_pattern_mirror import is_pattern_mirror
    require(_state(doc, body, insertion=True, authored_pattern=True) == doc.Meta[_STATE],
            "Keep the original source sketches, Pad, Pocket and pattern direction")
    tree = read_tree(str(source))
    feature = tree["features"][-1]
    archive = codecs()[0]["parse_archive"](raw)
    require(author.matches_first_pattern(raw, archive, feature), "The original pattern contains other native records")
    labels, _, _, count, _, _ = author.source_definition(archive, feature)
    mirror = body.Tip if is_pattern_mirror(body.Tip) else None
    pattern = mirror.BaseFeature if mirror is not None else body.Tip
    require(pattern.TypeId == "PartDesign::LinearPattern" and pattern.Mode == "Spacing" and pattern.Occurrences == count
            and abs(pattern.Length.Value - pattern.Offset.Value*(count-1)) < 1e-8, "Use the original equally spaced array")
    ids = []
    if mirror is not None:
        pocket, = pattern.Originals
        parent = pocket.Profile[0].AttachmentSupport
        plane, subs = mirror.MirrorPlane
        require(parent and plane == parent[0][0] and not any(subs) and not mirror.GeometryPattern
                and not mirror.ExpressionEngine and not mirror.Label2 and mirror.Placement.isIdentity()
                and list(mirror.Originals) in ([pattern], [pattern, pocket])
                and all(key in ("Originals", "MirrorPlane", "GeometryPattern") or 21 not in mirror.getPropertyStatus(key)
                        or "Transient" in mirror.getTypeOfProperty(key) for key in mirror.PropertiesList),
                "Select the original plane and the pattern, optionally followed by its Pocket")
        ids = [51, 44][:len(mirror.Originals)]
    _names([o.Label for o in body.Group])
    author.publish(body, target, (labels, pattern.Label, mirror.Label if mirror else None, count,
                                  pattern.Offset.Value, ids), same_solid)
    require(source.read_bytes() == raw, "The native pattern source changed while saving")
    return {MARKER: sha256(target.read_bytes()).hexdigest(), _INSERT: "0" if mirror else "2",
            _STATE: _state(doc, body, insertion=mirror is None, authored_pattern=mirror is None)}


def write(doc, body, source, target, same_solid):
    _check_leaf(target.name)
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], "The original native pattern Mirror changed after opening")
    if doc.Meta.get(_INSERT) == "Y":
        from . import native_corner_two_direction_save as second
        return second.write(doc, body, source, target, raw, same_solid)
    if doc.Meta.get(_INSERT) == "2":
        return _write_authored(doc, body, source, target, raw, same_solid)
    fs = [f for f in read_tree(str(source))["features"] if f.get("kind") != "plane"]
    from .native_pattern_mirror import PatternMirror
    mirror, pattern = body.Tip, body.Tip.BaseFeature
    insertion = doc.Meta.get(_INSERT) == "1"
    pattern_source = fs[-1] if insertion else fs[-2]
    require(isinstance(getattr(mirror, "Proxy", None), PatternMirror)
            and pattern_source.get("kind") == "native_corner_linear_pattern"
            and (insertion or fs[-1].get("kind") == _KIND)
            and (doc.Meta[_STATE] == _state(doc, body, insertion=insertion)
                 or doc.Meta[_STATE] == _state(doc, body, insertion=insertion, presentation=False)),
            "Keep the source sketches, Pad, Pocket, edge direction, plane and remaining feature properties")
    selects = list(mirror.Originals)
    pocket, = pattern.Originals
    require(selects in ([pattern], [pattern, pocket]), "Select the pattern alone or the pattern and its Pocket")
    if insertion:
        plane, subs = mirror.MirrorPlane
        require(plane in body.Group and plane.TypeId == "PartDesign::Plane" and plane.Label == fs[0]["parents"][0]
                and not any(subs) and not mirror.GeometryPattern and not mirror.Label2
                and mirror.Placement.isIdentity() and not mirror.ExpressionEngine
                and all(k in ("Originals", "MirrorPlane", "GeometryPattern") or 21 not in mirror.getPropertyStatus(k)
                        or "Transient" in mirror.getTypeOfProperty(k) for k in mirror.PropertiesList),
                "Select the existing Front Plane and use the default options for this feature Mirror")
    ids = [51] if len(selects) == 1 else [51, 44]
    old, new = "Mirrored pattern" if insertion else fs[-1]["name"], mirror.Label
    _names([f["name"] for f in (fs if insertion else fs[:-1])] + [new])
    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    streams = {k: v.expanded for k, v in archive.streams.items()}
    base = _append(streams, ids, target.name) if insertion else streams
    changes = {}
    before, after = pattern_source["D1Spacing"], pattern.Offset.Value
    require(pattern.Mode == "Spacing" and abs(pattern.Length.Value - after*(pattern.Occurrences-1)) < 1.e-9,
            "The linear pattern's total extent disagrees with its driving spacing")
    if abs(before-after) > 1.e-10:
        from .native_corner_pattern_pitch_records import rewrite_records
        from .native_stacked_pattern_pitch import rewrite_partition
        count = pattern.Occurrences
        changes.update(rewrite_records(base, label=pattern.Label, count=count,
                                       before_mm=before, after_mm=after, following_mirror=True))
        changes[PARTITION] = rewrite_partition(base[PARTITION], before, after, count=count, mirror_name=old,
                body_names=(old, pattern.Label, pocket.Label, pocket.BaseFeature.Label))
    data = {**base, **changes}
    if not insertion and ids != fs[-1]["source_ids"]:
        data[HISTORY] = replace_originals(data[HISTORY], old, old_ids=fs[-1]["source_ids"], new_ids=ids)
    if old != new:
        data[PARTITION] = rename_active(data[PARTITION], (old, pattern.Label, pocket.Label, pocket.BaseFeature.Label), new)
        _rename(data, old, new, 52, active_slot=104)
    data = model_leaf(data, target.name)
    index = "swXmlContents/Features"
    data[index] = _index(streams[index], target.name, streams["ModelStamps"], data["ModelStamps"])
    changes = {k: v for k, v in data.items() if v != streams[k]}
    result = codec["rewrite_archive"](archive, changes, relocate=True)
    with target.open("xb") as output:
        output.write(omit_display(codec, codec["parse_archive"](result)))
    tree = read_tree(str(target))
    reread = [f for f in tree["features"] if f.get("kind") != "plane"]
    require(not tree["errors"] and len(reread) == 6 and reread[-1].get("kind") == _KIND
            and reread[-1]["source_ids"] == ids and reread[-1]["plane"] == mirror.MirrorPlane[0].Label
            and reread[-1]["name"] == new and reread[-2]["D1TotalInstances"] == pattern.Occurrences
            and abs(reread[-2]["D1Spacing"]-after) < 1.e-9 and same_solid(body, target),
            "The saved part differs from the edited Mirror, its original selections or its solid")
    require(source.read_bytes() == raw, "The native pattern Mirror changed while saving")
    return {MARKER: sha256(target.read_bytes()).hexdigest(), _STATE: _state(doc, body), _INSERT: "0"}

