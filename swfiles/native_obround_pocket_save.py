# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the qualified face-mounted blind Pocket from the registered part exporter."""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from math import dist
from pathlib import PureWindowsPath
from struct import unpack_from
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import quoteattr

from . import native_obround_bore_save as bore
from . import native_obround_pocket_records as records
from . import native_obround_pocket_state as state
from .native_archive_cache import omit_display
from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_mirror_labels import _model_handle, document_stamp, model_leaf
from .native_counterbore_pmi import PMI
from .native_file_title_metadata import STREAM as FILE_INFO, rewrite_file_identity
from .native_loft_author import _check_leaf, _encoders
from .native_obround_author import BORE, END, PAD, SKETCH, SPAN, build_profile_streams
from .native_obround_author_profile import Profile, measure as measure_parent
from .native_obround_labels import _body_label, relabel_obround
from .native_obround_pmi_identity import localize_obround_pmi
from .native_obround_pocket_geometry import insert_partition
from .native_obround_pocket_profile import measure, stack
from .native_obround_thumbnails import omit_stale_thumbnails
from .part_save_version import format_from_streams
from .sldtree import read_tree
from .sldtree.obround_pocket_support import cut_timestamp


INDEX = "swXmlContents/Features"
MANAGER = "Contents/CMgr"


def fresh_candidate(doc):
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    bodies = [o for o in doc.RootObjects if o.TypeId == "PartDesign::Body"]
    if len(bodies) != 1:
        return False
    group = stack(bodies[0])
    if [o.TypeId for o in group] != ["Sketcher::SketchObject","PartDesign::Pad",
                                    "Sketcher::SketchObject","PartDesign::Pocket"]:
        return False
    return Counter(g.TypeId for g in group[0].Geometry) == {
        "Part::GeomLineSegment": 2, "Part::GeomArcOfCircle": 2, "Part::GeomCircle": 1}


def _parent_inputs(parent):
    return dict(original_center_m=tuple(x/1000 for x in parent.center_mm),
                original_diameter_m=parent.diameter_mm/1000, original_pad_m=parent.depth_mm/1000)


def _initial_pocket(pocket):
    return replace(pocket,center_xy_mm=(3.,1.),diameter_mm=2.5,depth_mm=2.25)


def _insert(streams, parent, pocket):
    center = tuple(x/1000 for x in pocket.center_xy_mm)
    parent_inputs = _parent_inputs(parent)
    changes = records.insert_records(streams, parent_center_m=parent_inputs["original_center_m"],
                                     parent_diameter_m=parent_inputs["original_diameter_m"],
                                     parent_height_m=parent_inputs["original_pad_m"],
                                     pocket_center_m=center, pocket_diameter_m=pocket.diameter_mm/1000,
                                     pocket_depth_m=pocket.depth_mm/1000, sketch_name=pocket.sketch_name,
                                     diameter_name=pocket.diameter_name, pocket_name=pocket.pocket_name)
    changes[PARTITION] = insert_partition(streams[PARTITION], **parent_inputs, pocket_center_m=center,
                                          pocket_diameter_m=pocket.diameter_mm/1000,
                                          pocket_depth_m=pocket.depth_mm/1000,
                                          feature_timestamp=cut_timestamp(changes[HISTORY]),
                                          pocket_label=pocket.pocket_name)
    return {**streams, **changes}


def _edit(streams, parent, before, after):
    from .native_obround_pocket_edit_geometry import edit_partition
    old_center = tuple(x/1000 for x in before.center_xy_mm)
    center = tuple(x/1000 for x in after.center_xy_mm)
    changes = records.edit_records(streams, before_center_m=old_center, before_diameter_m=before.diameter_mm/1000,
                                  before_depth_m=before.depth_mm/1000, center_m=center,
                                  diameter_m=after.diameter_mm/1000, depth_m=after.depth_mm/1000)
    changes[PARTITION] = edit_partition(streams[PARTITION], **_parent_inputs(parent), old_center_m=old_center,
                                        old_diameter_m=before.diameter_mm/1000, old_depth_m=before.depth_mm/1000,
                                        new_center_m=center, new_diameter_m=after.diameter_mm/1000,
                                        new_depth_m=after.depth_mm/1000)
    return {**streams, **changes}


def _pad_height(streams, parent, child, height):
    from .native_obround_pocket_parent import edit_parent_height
    from .native_obround_pocket_parent_height import resize_parent_height

    changes = edit_parent_height(streams,parent.depth_mm/1000,height/1000)
    changes[PARTITION] = resize_parent_height(
        streams[PARTITION], original_center_m=tuple(x/1000 for x in parent.center_mm),
        original_diameter_m=parent.diameter_mm/1000, before_m=parent.depth_mm/1000, after_m=height/1000,
        pocket_center_m=tuple(x/1000 for x in child.center_xy_mm), pocket_diameter_m=child.diameter_mm/1000,
        pocket_depth_m=child.depth_mm/1000)
    return {**streams, **changes}


def _edit_existing(streams, parent, original, child, height):
    if abs(height-parent.depth_mm) <= 1e-12:
        return _edit(streams,parent,original,child), parent
    updated = replace(parent,depth_mm=height)
    # Keep a valid blind Pocket through each intermediate operation. A deeper cut may
    # require the taller Pad, while a shallower cut must precede shortening the Pad.
    if height > parent.depth_mm:
        streams = _pad_height(streams,parent,original,height)
        return _edit(streams,updated,original,child), updated
    streams = _edit(streams,parent,original,child)
    return _pad_height(streams,parent,child,height), updated


def _bore(streams, parent, updated, child):
    from .native_obround_pocket_original_bore import edit_original_bore
    from .native_obround_pocket_parent_bore import edit_parent_bore

    args = dict(old_center_m=tuple(i/1000 for i in parent.center_mm),old_diameter_m=parent.diameter_mm/1000,
                new_center_m=tuple(i/1000 for i in updated.center_mm),new_diameter_m=updated.diameter_mm/1000)
    changed = edit_parent_bore(streams,**args)
    changed[PARTITION] = edit_original_bore(streams[PARTITION],**args,original_pad_m=parent.depth_mm/1000,
                                            pocket_center_m=tuple(i/1000 for i in child.center_xy_mm),
                                            pocket_diameter_m=child.diameter_mm/1000,pocket_depth_m=child.depth_mm/1000)
    return {**streams,**changed}


def _change_features(streams, parent, desired, original, child):
    if abs(parent.diameter_mm-desired.diameter_mm)<1e-12 and dist(parent.center_mm,desired.center_mm)<1e-12:
        return _edit_existing(streams,parent,original,child,desired.depth_mm)[0]
    def clear(stock, pocket):
        return dist(stock.center_mm,pocket.center_xy_mm) > (stock.diameter_mm+pocket.diameter_mm)/2 + 1e-7
    require(clear(desired,child), "The new through-hole overlaps the blind Pocket")
    if clear(desired,original):
        intermediate = replace(parent,center_mm=desired.center_mm,diameter_mm=desired.diameter_mm)
        streams = _bore(streams,parent,intermediate,original)
        return _edit_existing(streams,intermediate,original,child,desired.depth_mm)[0]
    require(clear(parent,child), "The old and new holes cross both original centers; save the Pocket at a clear intermediate position")
    streams, intermediate = _edit_existing(streams,parent,original,child,desired.depth_mm)
    return _bore(streams,intermediate,desired,child)


def _fresh(parent, child, leaf):
    originals = (((10.,0.),6.125,10.75), ((12.75,-.8125),4.875,7.25))
    xy,diameter,height = min(originals,key=lambda v: dist(parent.center_mm,v[0])+abs(parent.diameter_mm-v[1]))
    canonical = replace(parent,sketch=SKETCH,pad=PAD,span=SPAN,bore=BORE,end_radius=END,
                        center_mm=xy,diameter_mm=diameter,depth_mm=height)
    base = build_profile_streams(canonical,leaf)
    if parent.pad != PAD:
        # The solid's earlier rollback state must also carry the user's Pad name.
        base[PARTITION] = _body_label(base[PARTITION],PAD,parent.pad)
    initial = _initial_pocket(child)
    result = _insert(base,canonical,initial)
    result = _change_features(result,canonical,parent,initial,child)
    if (parent.sketch,parent.pad,parent.span,parent.bore,parent.end_radius) != (SKETCH,PAD,SPAN,BORE,END):
        labels = {26:parent.sketch,35:parent.pad,27:parent.span,28:parent.end_radius,29:parent.bore}
        result = relabel_obround(result,labels,pocket=True)
        if parent.pad != PAD:
            from .native_obround_pocket_parent import relabel_embedded_pad
            result[HISTORY] = relabel_embedded_pad(result[HISTORY],PAD,parent.pad)
    return base,result


def _index(data, leaf, old_stamp, new_stamp):
    root = fromstring(data)
    part, = root.findall("./{*}swHeader/{*}swFile")
    model, = root.findall("./{*}swModelList/{*}swModel")
    cfg, = root.findall("./{*}swConfigurationList/{*}swConfiguration")
    ext, = root.findall("./{*}swExtFeatureList")
    require(cfg.get("swName") == model.get("swConfigurationName") == "Default" and cfg.get("swID") == "0"
            and part.get("swDocType") == "PART" and part.get("swCreationTime") == str(unpack_from("<I",old_stamp)[0])
            and model.get("swLastModifiedStamp") == str(unpack_from("<I",old_stamp,4)[0])
            and ext.get("swObjCount") == "0" and not len(ext),
            "The part index has an unrecognized document, configuration or external feature")
    # Native 2024 stores a file path in both rows, and a stem in the configuration reference.
    for node, key, new in ((part,"swPath",leaf), (model,"swName",leaf), (cfg,"swReference",PureWindowsPath(leaf).stem),
                           (model,"swLastModifiedStamp",str(unpack_from("<I",new_stamp,4)[0]))):
        previous = node.attrib[key]
        old = (key+"="+quoteattr(previous)).encode()
        require(data.count(old) == 1, "The native part index has an ambiguous " + key)
        data = data.replace(old,(key+"="+quoteattr(new)).encode())
    return data


def _named(original, result, leaf):
    streams = model_leaf(result,leaf)
    stem, streams[CONFIG] = records.reframe_title(result[CONFIG],streams[CONFIG])
    streams[MANAGER], manager_stem = _model_handle(result[MANAGER],leaf)
    require(manager_stem == stem, "The native manager and model have different names")
    streams[PMI] = records.localize_pmi(result[PMI],stem)
    streams[INDEX] = _index(original[INDEX],leaf,document_stamp(original),document_stamp(result))
    if FILE_INFO in streams:
        streams[FILE_INFO] = rewrite_file_identity(streams[FILE_INFO],leaf)
    return streams


def _verify(body, target, parent, pocket, same_solid):
    actual, cut = state.definition(read_tree(str(target)))
    require((actual.sketch, actual.pad, actual.end_radius, actual.bore, actual.span) ==
            (parent.sketch, parent.pad, parent.end_radius, parent.bore, parent.span)
            and dist(actual.center_mm,parent.center_mm)<1e-7 and abs(actual.diameter_mm-parent.diameter_mm)<1e-7
            and abs(actual.depth_mm-parent.depth_mm)<1e-7 and state.equivalent(cut,pocket)
            and same_solid(body,target), "The saved Pocket tree, driving selections or solid differ from FreeCAD")


def _source_parent(doc, body, tree, base):
    sketch, pad_name, hole, diameter, height = bore.definition(tree)
    base_sk, pad, new_sk, pocket = stack(body)
    appended = (new_sk, pocket)
    signature, dia, center = bore.fingerprint(doc,body,hole,appended=appended)
    stored = doc.Meta[bore.STATE]
    if not stored.startswith("P3:"):
        old_length = None if stored.startswith("P2:") else height*1000
        signature = bore.fingerprint(doc,body,hole,legacy_depth=old_length,
                                     legacy_center=(10.,0.),appended=appended)[0]
    require(signature == stored, "The original sketch, Pad or unrelated properties changed outside the supported edits")
    stock = next(f["sketch"] for f in tree["features"] if f["name"] == sketch)
    names = {kind: name for name, kind, _, _ in stock["native_obround_drivers"]}
    circle, = [g for g in stock["segments"] if g.get("full_circle")]
    parent = Profile(sketch,pad_name,names["Radius"],hole,names["Distance"],tuple(circle["center"][:2]),
                     diameter*1000,height*1000)
    desired = replace(parent,sketch=base_sk.Label,pad=pad.Label,center_mm=center,diameter_mm=dia,
                      depth_mm=pad.Length.Value)
    streams = dict(base)
    title = fromstring(base[KEYWORDS][base[KEYWORDS].index(b"<?xml "):]).attrib["Name"]
    streams[PMI] = localize_obround_pmi(base[PMI],title)
    return streams,parent,desired


def write(doc, body, target, same_solid, source=None):
    _check_leaf(target.name)
    child = measure(body)
    archive = None
    codec = codecs()[0]
    if source is None:
        parent = measure_parent(doc,body,following=stack(body)[2:])
        base,result = _fresh(parent,child,target.name)
    else:
        raw = source.read_bytes()
        existing = bool(doc.Meta.get(state.MARKER))
        marker = state.MARKER if existing else bore.MARKER
        require(sha256(raw).hexdigest() == doc.Meta[marker], "The source obround changed since it was opened")
        archive = codec["parse_archive"](raw)
        base = {name:v.expanded for name,v in archive.streams.items()}
        require(format_from_streams(base) == 17000 and base["Header2"] == base[HEADER] and
                {k for k in base if k.startswith("Contents/Config-") and k.endswith(("-Partition","-ResolvedFeatures"))}
                == {PARTITION,HISTORY}, "Expected a 2024 part with one editable configuration")
        tree = read_tree(str(source))
        if existing:
            parent, before = state.definition(tree)
            stored = doc.Meta.get(state.STATE,"")
            legacy_circle = None
            if stored.startswith("C1:"):
                sketch = next(f["sketch"] for f in tree["features"] if f["name"] == parent.sketch)
                legacy_circle, = [g for g in sketch["segments"] if g.get("full_circle")]
            signature, child = state.fingerprint(doc,body,original_height=parent.depth_mm,
                                                 bore_name=parent.bore,legacy_circle=legacy_circle)
            require(signature == stored,
                    "The original sketch, Pad or Pocket changed outside its supported dimensions and circle positions")
            _,_,live_diameter,live_center = bore.live_bore(stack(body)[0],parent.bore)
            desired = replace(parent,center_mm=live_center,diameter_mm=live_diameter,
                              depth_mm=body.Tip.BaseFeature.Length.Value)
            result = _change_features(base,parent,desired,before,child)
            parent = desired
        else:
            streams, parent, desired = _source_parent(doc,body,tree,base)
            from .native_obround_parent_identity import authored_parent_leaf
            original_leaf = authored_parent_leaf(raw,base,parent)
            if original_leaf:
                _,result = _fresh(desired,child,original_leaf)
            else:
                initial = _initial_pocket(child)
                result = _insert(streams,parent,initial)
                result = _change_features(result,parent,desired,initial,child)
            parent = desired
    result = _named(base,result,target.name)
    if archive is None:
        data = _encoders()["build"](dict(sorted(result.items())))
    else:
        changes = {k:v for k,v in result.items() if v != base[k]}
        data = codec["rewrite_archive"](archive,changes,relocate=True)
        data = omit_display(codec,codec["parse_archive"](data))
        if result[PARTITION] != base[PARTITION]:
            data = omit_stale_thumbnails(codec,codec["parse_archive"](data))
    with target.open("xb") as out:
        out.write(data)
    _verify(body,target,parent,child,same_solid)
    return {state.MARKER: sha256(data).hexdigest(), state.STATE: state.fingerprint(doc,body,bore_name=parent.bore)[0]}

