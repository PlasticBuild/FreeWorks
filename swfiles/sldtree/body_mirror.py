# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and rewrite the measured origin-plane MirrorSolid record."""

from dataclasses import dataclass
from math import isfinite
from struct import pack, pack_into, unpack_from

from .archive import read_classes


LABELS = ("Right Plane", "Top Plane", "Front Plane")
NORMALS = ((1.,0.,0.), (0.,1.,0.), (0.,0.,1.))
FRAME = (
    (0.,0.,1.,0.,1.,0.,-1.,0.,0.),
    (1.,0.,0.,0.,0.,1.,0.,-1.,0.),
    (),
)
TAIL = pack("<7dB",0.,0.,0.,1.,0.,0.,0.,0)
EXTENTS = ((.0066,.011), (.0165,.0066), (.0165,.011))


@dataclass(frozen=True)
class MirrorReference:
    feature_name: str
    axis: int
    plane_offset: int
    matrix_offset: int
    body_id: int


def decode(payload, names, *, following_operation=None):
    end = len(payload) if following_operation is None else following_operation
    declared = read_classes(payload[:end])
    mirror = [at for at,kind in declared if kind=="moMirrorSolid_c"]
    if len(mirror)!=1:
        return None
    start = mirror[0]
    owners = [row for row in names if row.offset==start+21 and row.object_id is not None]
    planes = [at for at,kind in declared if at>start and kind=="moPlaneRef_w"]
    matrices = [at for at,kind in declared if at>start and kind=="moMatrixIndexHelper_c"]
    if len(owners)!=1 or len(planes)!=1 or len(matrices)!=1:
        return None
    at,helper = planes[0],matrices[0]
    tail_size = 202 if following_operation is None else 198
    if not (helper+tail_size==end and helper-at in (317,389)):
        return None
    plane = payload[at:helper]
    markers = b"\x68\x42\0\0"
    if plane[101:105]!=markers or plane[65:81]!=b"\xff"*16 or plane[81:101]!=bytes(20):
        return None
    object_id,stamp = unpack_from("<II",plane,105)
    if object_id not in (2,3,4) or not stamp:
        return None
    axis = 4-object_id
    if unpack_from("<II",plane,115)!=(axis+1,1) or unpack_from("<3d",plane,235)!=NORMALS[axis]:
        return None
    if plane[259]!=bool(FRAME[axis]) or plane[-len(TAIL):]!=TAIL:
        return None
    if unpack_from(f"<{len(FRAME[axis])}d",plane,260)!=FRAME[axis]:
        return None
    x, negative_x, y, negative_y = unpack_from("<4d",plane,179)
    if (x, y) != EXTENTS[axis] and following_operation is None:
        return None
    if (negative_x, negative_y) != (-x, -y) or not all(isfinite(v) and v > 0 for v in (x, y)):
        return None
    datum = [row for row in names if row.object_id==object_id and row.value==LABELS[axis]]
    if len(datum)!=1 or datum[0].offset>=start:
        return None
    selection = payload[helper+46:helper+79]
    if selection[:14]!=bytes.fromhex("0100000000000000010000000100"):
        return None
    first,second,kind = unpack_from("<HHI",selection,14)
    a,b = unpack_from("<II",selection,25)
    if not (first & second & 0x8000) or kind!=2 or not a or a!=b:
        return None
    return MirrorReference(owners[0].value,axis,at,helper,a)


def rewrite(payload, layout, axis):
    at = layout.plane_offset
    prefix = bytearray(payload[at:at+259])
    pack_into("<I",prefix,105,4-axis)
    pack_into("<I",prefix,115,axis+1)
    x,y = EXTENTS[axis]
    pack_into("<4d",prefix,179,x,-x,y,-y)
    pack_into("<3d",prefix,235,*NORMALS[axis])
    frame = FRAME[axis]
    matrix = bytes((bool(frame),))+pack(f"<{len(frame)}d",*frame)+TAIL
    return payload[:at]+prefix+matrix+payload[layout.matrix_offset:]
