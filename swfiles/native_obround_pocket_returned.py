# SPDX-License-Identifier: LGPL-2.1-or-later
"""Apply the two measured circular Pocket insertions to native-resaved Pad histories."""
from functools import lru_cache
from hashlib import sha256
import json
from struct import pack, pack_into, unpack_from
import zlib

from .native_body_position import HEADER, require
from .native_corner_mirror_labels import _declaration, _string, authors
from .native_corner_pocket_append import _patch
from .native_grid_labels import DOCUMENT_CONTENTS, _wide
from .native_loft_author import TRIAL


MODELS = {
    "NativeReturnB": ((.01225, -.0006875), .0055625, .0088125),
    "TrimmedNative": ((.010, 0.), .0059375, .0074375),
}
_MANAGER = "Contents/CMgr"


@lru_cache(maxsize=1)
def _controls():
    raw = (TRIAL/"obround-returned-top-pocket-2024.bin").read_bytes()
    require(sha256(raw).hexdigest()=="2c8321a991ff2feb42879bd2dc9de0c07981810c430c29def23f73d95c3efc71",
            "The returned obround Pocket insertion records changed")
    return json.loads(zlib.decompress(raw))


def _history_count(header):
    start=_declaration(header,b"suObList")
    end=_declaration(header,b"moExtObject_c")-6-len("moExtObject_c")
    features=unpack_from("<H",header,start)[0]
    events=0
    for code,label in enumerate(("Created","Modified")):
        text=_wide(label)
        i=start
        count=0
        while (i:=header.find(text,i,end))>=0:
            declared=(code==0 and count==0 and
                      header[i-10-len("moStamp_c")-6:i-10]==pack("<3H",65535,1,9)+b"moStamp_c" and
                      header[i-10:i-8]==bytes(2))
            require(declared or header[i-12:i-8]==pack("<HH",0x800a,code),
                    "Unexpected feature history event class")
            count+=1
            i+=len(text)
        if code==0:
            require(count==features,"The original feature history roster is incomplete")
        events+=count
    at=_declaration(header,b"moCStringHandle_c")
    _,slot=_string(header,at)
    return features,events,slot,unpack_from("<H",header,slot)[0]


def _retain_event_references(source, expanded):
    # Native CArchive allocates one entry per feature history and per event.
    # Its next class reference follows all of them. The source retains two
    # Modified events which an ordinary SOLIDWORKS idle save had omitted.
    old_count,old_events,_,old_alias=_history_count(source)
    count,events,position,current=_history_count(expanded)
    require((old_count,old_events,old_alias)==(26,35,0x8049) and
            (count,events,current)==(28,39,0x804d),"Unmeasured object map after feature history insertion")
    result=bytearray(expanded)
    pack_into("<H",result,position,old_alias+(count-old_count)+(events-old_events))
    return bytes(result)


def apply(normalized, family, stem, pocket_name):
    model = dict(normalized)
    model[HEADER], source_authors = authors(model[HEADER])
    # This existing user-generated named entry is inherited from the parent.
    # Normalize only for matching and put the exact original text back.
    before = _wide(stem+"@User Generated")
    canonical = _wide("FreeWorksObround@User Generated")
    inherited = before in model[_MANAGER]
    if inherited:
        require(model[_MANAGER].count(before)==1,"Ambiguous user-generated configuration label")
        model[_MANAGER]=model[_MANAGER].replace(before,canonical)
    spec = _controls()[family]
    result = {k:_patch(model[k],record) for k,record in spec["records"].items()}
    result[HEADER]=_retain_event_references(model[HEADER],result[HEADER])
    result[HEADER], _ = authors(result[HEADER],source_authors)
    if inherited:
        require(result[_MANAGER].count(canonical)==1,"The original user-generated entry changed")
        result[_MANAGER]=result[_MANAGER].replace(canonical,before)
    prefix = pack("<III",1,1,102)
    old=prefix+_wide("BlindPocket")+pack("<I",1)+_wide("Default")
    new=prefix+_wide(pocket_name)+pack("<I",1)+_wide("Default")
    require(result[DOCUMENT_CONTENTS].count(old)==1,"The new active body's indexed name is ambiguous")
    result[DOCUMENT_CONTENTS]=result[DOCUMENT_CONTENTS].replace(old,new)
    for key,(start,finish) in spec["stamps"].items():
        require(model[key]==bytes.fromhex(start),"The returned part has an unrecognized revision")
        result[key]=bytes.fromhex(finish)
    return result
