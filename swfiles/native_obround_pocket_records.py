# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add an owned circular top-face sketch and blind Pocket to two qualified 2024 Pad states."""
from functools import lru_cache
from hashlib import sha256
import json
from math import dist, isclose
from struct import pack, pack_into, unpack_from
import zlib

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, require
from .native_corner_mirror_labels import _model_handle, _string, authors, history_labels, model_leaf
from .native_corner_pocket_append import _patch
from .native_corner_pocket_labels import _located, _names, _replace
from .native_counterbore_pmi import PMI
from .native_formed_recipient_metadata import DISPLAY_STAMP
from .native_grid_labels import _wide
from .native_loft_author import TRIAL
from .native_obround_config import reframe_title as reframe_parent
from .native_obround_pocket_annotations import add_pmi, keywords, localize_pmi
from .native_obround_pocket_edit import edit_records
from . import native_obround_pocket_returned as returned
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.obround_pocket_support import cut_timestamp


_CANONICAL = "FreeWorksObround.SLDPRT"
_MANAGER = "Contents/CMgr"
_MODELS = {
    "A": ((.010, 0.), .006125, .01075),
    "B": ((.01275, -.0008125), .004875, .00725),
    **returned.MODELS,
}
_NEW = ((.003,.001), .0025, .00225)
_STANDARD = {36:"PocketSketch", 37:"PocketDiameter", 44:"BlindPocket"}


def _config(data, solid_features=2):
    classes = read_classes(data)
    require(classes[:2] == [(0,"moPart_c"), (26,"moNodeName_c")], "Unknown native part configuration")
    obj = [at for at,name in classes if name == "moAtom_c"]
    require(len(obj)==1, "The Pocket body roster is ambiguous")
    require(solid_features in (2,3,4), "Unrecognized number of native obround solid features")
    prologue = bytes(6) + pack("<II", 100+solid_features, solid_features)
    boundary = obj[0] - len(prologue) - 4
    name, end = _string(data,26+6+len("moNodeName_c"))
    require(name and end < boundary and data[boundary+4:obj[0]] == prologue
            and unpack_from("<I",data,boundary)[0] == len(data)-boundary-4,
            "The native obround configuration section is incomplete")
    return name,end,boundary


def reframe_title(original, renamed, *, solid_features=2):
    name, end, old_boundary = _config(original, solid_features)
    _, new_end, new_boundary = _config(renamed, solid_features)
    start = 26+6+len("moNodeName_c")
    require(unpack_from("<I",original,14)[0]==old_boundary-18 and original[:start]==renamed[:start]
            and original[end:]==renamed[new_end:], "Expected only a new four-feature model title")
    return name, renamed[:14]+pack("<I",new_boundary-18)+renamed[18:]


@lru_cache(maxsize=1)
def _records():
    raw = (TRIAL/"obround-top-pocket-model-2024.bin").read_bytes()
    require(sha256(raw).hexdigest()=="c2a37e1845a1708191f428475f88c3c2588babc6f788d7986e47a8198929c2a0",
            "The bundled obround top Pocket records changed")
    return json.loads(zlib.decompress(raw))


def _bind_new_event_authors(header):
    """Bind the two new feature events to entries in this part's own author table."""
    _, source_authors = authors(header)
    result = bytearray(header)
    for owner in (36, 44):
        marker = pack("<I", owner) + _wide(_STANDARD[owner])
        require(header.count(marker) == 1, "Expected one creation history for the new feature")
        pos = header.index(marker) - 66
        require(pos >= 0 and header[pos:pos+8] == pack("<4H",0x8008,2,0x800a,0)
                and header[pos+16:pos+34] == _wide("Created")
                and header[pos+34:pos+38] == pack("<2H",0x800a,1)
                and header[pos+46:pos+66] == _wide("Modified"),
                "Unrecognized creation or modification event on the new feature")
        for offset in (pos+8, pos+38):
            actor = unpack_from("<I",header,offset)[0]
            require(actor in (0,1), "Unknown native feature author index")
            if actor >= len(source_authors):
                pack_into("<I",result,offset,0)
    return bytes(result)


def _insert_labels(history, header, targets):
    names = read_names(history)
    bound = {r.object_id:r for r in names if r.object_id is not None}
    require([k for k in bound if k>=26] == [26,35,36,44], "The source tree has unrecognized feature owners")
    by_name = {n.offset:n for n in names}
    s = [s for s in read_scalars(history,names,sw_version=17000) if s.object_id==37 and not s.retired]
    require(len(s)==1 and bound[36].offset<s[0].name_offset<bound[44].offset,
            "The circular sketch diameter has another owner")
    rows = {36:bound[36], 37:by_name[s[0].name_offset], 44:bound[44]}
    require({k:r.value for k,r in rows.items()}==_STANDARD,"The added native feature names changed")
    _names([targets[36],targets[44],*(n.value for n in bound.values() if n.object_id not in (36,44))])
    _names([targets[37]])
    header_edits = []
    for k in (36,44):
        prefix = pack("<I",k)
        old = prefix+_wide(rows[k].value)
        header_edits.append(_located(header,old,prefix+_wide(targets[k])))
    return history_labels(history,rows,targets), _replace(header,header_edits)


def insert_records(streams, *, parent_center_m, parent_diameter_m, parent_height_m,
                   pocket_center_m, pocket_diameter_m, pocket_depth_m, sketch_name, diameter_name, pocket_name):
    """Return modified model records, preserving source identity; the solid and file index are separate."""
    matches = [k for k,(center,d,h) in _MODELS.items() if dist(parent_center_m,center)<2e-14
               and isclose(parent_diameter_m,d,abs_tol=2e-14,rel_tol=0)
               and isclose(parent_height_m,h,abs_tol=2e-14,rel_tol=0)]
    require(len(matches)==1 and streams[HEADER]==streams["Header2"], "Unqualified original obround Pad")
    require(dist(pocket_center_m,_NEW[0])<2e-14 and isclose(pocket_diameter_m,_NEW[1],abs_tol=2e-14,rel_tol=0)
            and isclose(pocket_depth_m,_NEW[2],abs_tol=2e-14,rel_tol=0), "Unmeasured circular Pocket dimensions")
    normalized = model_leaf(streams,_CANONICAL)
    stem, normalized[CONFIG] = reframe_parent(streams[CONFIG],normalized[CONFIG])
    normalized[_MANAGER], title = _model_handle(streams[_MANAGER], _CANONICAL)
    require(stem == title, "The original configuration manager and native part refer to different models")
    family = matches[0]
    if family in returned.MODELS:
        filled = returned.apply(normalized,family,stem,pocket_name)
    else:
        filled = {key:_patch(normalized[key], record) for key, record in _records()[family].items()}
        require(streams["ModelStamps"] == pack("<III",1795852175,118,105) and
                streams[DISPLAY_STAMP] == pack("<IH",118,0), "The inherited native obround revision changed")
        filled["ModelStamps"] = pack("<III",1795852175,138,111)
        filled[DISPLAY_STAMP] = pack("<IH",138,0)
    targets = dict(zip((36,37,44),(sketch_name,diameter_name,pocket_name),strict=True))
    filled[HISTORY],filled[HEADER] = _insert_labels(filled[HISTORY],_bind_new_event_authors(filled[HEADER]),targets)
    filled["Header2"] = filled[HEADER]
    model = {**normalized, **filled}
    restored = model_leaf(model, stem + ".SLDPRT")
    _, restored[CONFIG] = reframe_title(filled[CONFIG],restored[CONFIG])
    restored[_MANAGER], _ = _model_handle(filled[_MANAGER],stem+".SLDPRT")
    result = {k:restored[k] for k in (*filled,)}
    owned = [s for s in read_scalars(result[HISTORY],read_names(result[HISTORY]),sw_version=17000)
             if s.object_id in (37,39) and not s.retired]
    require(len(owned)==2 and [s.object_id for s in owned]==[37,39], "Missing inserted circular Pocket drivers")
    amounts=tuple(s.value for s in owned)
    labels=(sketch_name,diameter_name,pocket_name)
    result[PMI] = add_pmi(streams[PMI],stem,labels,*amounts)
    result[KEYWORDS] = keywords(streams[KEYWORDS],streams[CONFIG],labels,(None,None),amounts)
    require(cut_timestamp(result[HISTORY])>0, "Missing native cut generation")
    return result

