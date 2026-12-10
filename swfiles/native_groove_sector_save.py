# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save angle changes to the second, subtractive Revolution on the measured two-sketch ring."""
from hashlib import sha256
from math import degrees, isclose

from .native_body_position import HISTORY, PARTITION, codecs, read_source, require
from .native_grid_restored_rows import restored_display_rows
from .native_groove_angle_metadata import _local_leaf, read_groove, rewrite_metadata
from .native_groove_sector_geometry import rewrite_partition
from .native_obround_origin_view import append_signature
from .native_pattern_mirror_save import _body_touched, _default_tree_rows, _origin_axis
from .native_revolve_archive import GRAPHICS_2024, without_graphics
from .native_ujoint_bundle import _model_state
from .part_save_version import format_from_streams
from .sldtree import read_tree

MARKER = "FreeWorksNativeGrooveSector"
STATE = MARKER+"State"


def _features(tree):
    features = [f for f in tree["features"] if f.get("kind")!="plane"]
    require(len(features)==4 and not tree["errors"], "Expected two native sketch and Revolution pairs")
    first, boss, second, cut = features
    require(first["type"]==second["type"]=="ProfileFeature" and (boss.get("operation"),cut.get("operation"))==("join","cut")
            and boss["revolution_axis"]["profile_id"]==26 and cut["revolution_axis"]["profile_id"]==32 and
            all(turn["revolution_axis"]["entity_index"]==4 and not turn["reverse"] for turn in (boss,cut)) and
            isclose(degrees(boss["angle"]),360,abs_tol=1e-9), "Unrecognized native boss, groove or selected axes")
    return first,boss,second,cut


def _state(doc,body,tree,expected=None):
    first,boss,second,cut = [doc.getObjectsByLabel(f["name"]) for f in _features(tree)]
    (s1,), (f1,), (s2,), (f2,) = first,boss,second,cut
    require(body.Tip==f2 and f2.BaseFeature==f1 and f1.TypeId=="PartDesign::Revolution" and
            f2.TypeId=="PartDesign::Groove" and all(turn.Profile[0]==sk and turn.ReferenceAxis==(sk,["Axis"]) and
            not turn.Reversed and not turn.Suppressed and not turn.Midplane for sk,turn in ((s1,f1),(s2,f2))),
            "Keep both original profiles, native feature operations and their selected axes")
    # The tool writes only the terminal angle. The full native boss and both
    # sketches are independently included in the model-property fingerprint.
    allowed={body.Name:{"Shape"},s1.Name:{"Shape"},s2.Name:{"Shape"},f1.Name:{"Shape","AddSubShape"},
             f2.Name:{"Shape","AddSubShape","Angle"}}
    allowed.update((p.Name,{"Shape"}) for p in body.Group if p.TypeId=="PartDesign::Plane")
    normalizers={o.Name:_origin_axis for o in body.Origin.OriginFeatures if o.TypeId=="App::Line"}
    normalizers[body.Name]=_body_touched
    options=dict(editable_properties=allowed,property_normalizers=normalizers,
                 omitted_objects=(*_default_tree_rows(doc,body),*restored_display_rows(doc,body)),
                 stable_body_link=True,stable_planar_attacher=True)
    return append_signature(doc,body,_model_state,options,expected)


def rewrite(data, angle, leaf=None):
    codec=codecs()[0]
    arc=codec["parse_archive"](data)
    streams={name:entry.expanded for name,entry in arc.streams.items()}
    require(format_from_streams(streams)==17000 and
            {k for k in streams if k.endswith(("-Partition","-ResolvedFeatures"))}=={HISTORY,PARTITION},
            "Expected one SOLIDWORKS 2024 Groove configuration")
    title=_local_leaf(streams)
    require(leaf is None or title.casefold()==leaf.casefold(), "Save this Groove edit under its original native model name "+title)
    _,cut=read_groove(streams[HISTORY])
    before=degrees(cut.radians)
    if isclose(before,angle,rel_tol=0.,abs_tol=1e-10):
        angle=before
    changes=rewrite_metadata(streams,angle)
    geometry=rewrite_partition(streams[PARTITION],before,angle)
    if not changes and geometry==streams[PARTITION]:
        return data
    changes[PARTITION]=geometry
    graphics=GRAPHICS_2024.intersection(streams)
    require(not graphics or graphics==GRAPHICS_2024, "Unrecognized Groove display cache inventory")
    result=codec["rewrite_archive"](arc,changes,relocate=True)
    if graphics:
        result,_=without_graphics(codec,codec["parse_archive"](result),graphics)
    return result


def remember(doc,body,path,tree):
    try:
        *_,cut=_features(tree)
        angle=degrees(cut["angle"])
        require(90<angle<180 and abs(body.Tip.Angle.Value-angle)<1e-8, "Unqualified Groove angle")
        raw=read_source(path)
        require(rewrite(raw,angle)==raw, "The exact Groove source disagrees with its feature history")
        token=_state(doc,body,tree)
    except (AttributeError,IndexError,KeyError,OSError,TypeError,ValueError,RuntimeError):
        return
    doc.Meta={**doc.Meta,MARKER:sha256(raw).hexdigest(),STATE:token}


def write(doc,body,source,target,version,same_solid):
    require(version==17000,"Save the Groove in the original 2024 format")
    raw=read_source(source)
    require(sha256(raw).hexdigest()==doc.Meta[MARKER],"The original Groove document changed since Open")
    tree=read_tree(str(source))
    expected=doc.Meta[STATE]
    require(_state(doc,body,tree,expected)==expected,"Only the terminal Groove angle can be written for this ring")
    angle=body.Tip.Angle.Value
    data=rewrite(raw,angle,target.name)
    with target.open("xb") as stream:
        stream.write(data)
    cold=_features(read_tree(str(target)))[-1]
    require(abs(degrees(cold["angle"])-angle)<1e-8 and same_solid(body,target),
            "Native Groove history or material differs from the FreeCAD edit")
    return sha256(data).hexdigest()

