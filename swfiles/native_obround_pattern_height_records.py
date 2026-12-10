# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the obround Pad, its selected upper face and the native pattern's display attachments."""
from math import isclose, isfinite
from struct import pack_into, unpack_from

from .native_body_position import CONFIG, HISTORY, KEYWORDS, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_grid_labels import _wide
from .native_obround_pad_annotations import _bounds, _index
from .native_obround_pattern_indices import _inspect
from .native_obround_pmi_identity import _CONFIG
from .native_obround_pocket_edit import _set
from .native_obround_pocket_parent import rewrite_attached_height
from .sldtree.archive import read_names, read_scalars
from .sldtree.obround_pattern import _direction, _mirror_settings
from .sldtree.obround_pocket_support import _declaration, _face_owner


def _pattern_height(history,features,before,after,pitch):
    outline,cut,pattern=features[2:5]
    mirror=features[5] if len(features)==6 else None
    shift=8 if mirror else 4
    parent=_face_owner(history[outline.offset:cut.offset],before,shift)
    start=pattern.offset+2+len(_wide(pattern.value))
    stop=mirror.offset-23 if mirror else len(history)
    segment=history[start:stop]
    require(_direction(segment,before,parent,bool(mirror)), "The original upper Pad edge is not the pattern direction")
    changed=bytearray(history)
    edge=start+segment.index(_declaration("moCompEdge_c"))
    _set(history,changed,edge+398,(before,),(after,))
    # D1, D2 and D4 each attach one displayed endpoint to the seed sketch.
    # D3 attaches both its ends and a separate projection in the dimension plane.
    values={n.value:n for n in read_names(history) if pattern.offset<n.offset<stop}
    require(set(values)=={"D1","D2","D3","D4","D5","D6"}, "Different curved pattern display parameters")
    for name,delta,y in (("D1",-274,.002125),("D2",-233,.002125),("D4",-233,.022125)):
        pos=values[name].offset+delta
        _set(history,changed,pos-16,(.003,y,before),(.003,y,after))
    scalar,=read_scalars(history,[values["D3"]],sw_version=17000)
    require(not scalar.retired and scalar.object_id==46 and isclose(scalar.value,pitch,abs_tol=2e-15,rel_tol=0),
            "The declared native pattern spacing differs from its projection")
    at=scalar.offset
    _set(history,changed,at+31,(.003,.002125,before),(.003,.002125,after))
    _set(history,changed,at+55,(.003+pitch,.002125,before),(.003+pitch,.002125,after))
    _set(history,changed,at+228,(-.003,-before,.002125),(-.003,-after,.002125))
    if mirror:
        m=mirror.offset+2+len(_wide(mirror.value))
        settings=_mirror_settings(history[m:])
        require(settings is not None and settings[:3]==((51,),False,3),
                "Expected the terminal feature Mirror of the original linear pattern about the Top datum")
        # The selection stores the datum extents from immediately before the
        # last successful native edit. Its signed pair lags the document box.
        horizontal,reverse,extent,negative=unpack_from("<4d",history,m+963)
        require((horizontal,reverse)==(.0165,-.0165) and isfinite(extent)
                and extent>0 and negative==-extent, "Unknown saved Mirror datum extents")
        half=before/2
        previous_extent=half+half*.1
        _set(history,changed,m+979,(extent,negative),(previous_extent,-previous_extent))
    return changed[pattern.offset:]


def rewrite_height_records(streams, *, before_mm, after_mm):
    """Return the changed model, bound-face, dimension, index and document bounds records in mm."""
    require(all(isfinite(v) and v>0 for v in (before_mm,after_mm)), "Use a finite positive original Pad height")
    h=streams[HISTORY]
    names=read_names(h)
    owners=[n for n in names if n.object_id is not None]
    require(len(owners)>=5, "The native history has no complete obround pattern")
    count=6 if owners[-1].object_id==52 else 5
    features=owners[-count:]
    require([n.object_id for n in features]==[26,35,36,44,51,52][:count],
            "Expected stock, blind Pocket, curved pattern and optional feature Mirror")
    title,nodes,_,_,pitch=_inspect(streams)
    pattern=features[4]
    prefix,pad,before=rewrite_attached_height(h[:pattern.offset],before_mm/1000,after_mm/1000,pattern_followers=count-4)
    after=after_mm/1000
    require(nodes["35"].get("Name")==pad, "The native search index refers to a different stock producer")
    if prefix==h[:pattern.offset]:
        return {}
    suffix=_pattern_height(h,features,before,after,pitch/1000)
    changed=_bounds(streams,before,after)
    changed[HISTORY]=prefix+suffix
    changed[KEYWORDS]=_index(streams[KEYWORDS],streams[CONFIG],pad,before,after)
    pmi=bytearray(streams[PMI])
    bare=b"<objID=0>"
    local=bare+_CONFIG+(title+".SLDPRT>").encode()
    at=caption_offset(pmi,("D1@"+pad).encode(),b"<DIM>",dimension_type=1,reference_owner=bare,qualified_owner=local)
    require(unpack_from(">d",pmi,at)[0]==before, "The original stock's semantic and driving lengths disagree")
    pack_into(">d",pmi,at,after)
    changed[PMI]=bytes(pmi)
    return {key:value for key,value in changed.items() if value!=streams[key]}
