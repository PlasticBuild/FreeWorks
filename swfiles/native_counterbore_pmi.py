# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and update the named counterbore dimension captions in the native PMI cache."""

from math import isfinite
from struct import pack_into, unpack_from


PMI = 'Contents/PMISemanticDataDB'
CAPTIONS = {
    'through': (b'Thru Hole Dia.@Sketch3', b'<MOD-DIAM><DIM>'),
    'thickness': (b'Thru Hole Depth@Sketch3', b'<DIM>'),
    'counterbore': (b"C'Bore Dia.@Sketch3", b'<MOD-DIAM><DIM>'),
    'depth': (b"C'Bore Depth@Sketch3", b'<DIM>'),
}
MAP_HEAD = b'\xa8dimItems\x91\x87\xa5class\xaaDimSemData\xaadimSubType'
MAP_TAIL = b'\xa7isBasic\xc2\xacisInspection\xc2\xafisReferenceOnly\xc2\xacvalPrecision'
VALUE = b'\xa5value\xcb'
INSTANCE = b'\xadinstanceCount\x01\xacsupressState\xc2'


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def short_string(text):
    require(len(text)<32, 'Unexpected PMI string length')
    return bytes((0xa0+len(text),))+text


def caption_string(text):
    if len(text) < 32:
        return short_string(text)
    require(len(text) < 256, "The native annotation caption exceeds the measured string length")
    return bytes((0xd9, len(text))) + text


def caption_offset(data, caption, format_text, subtype=b'Linear', *, dimension_type=0,
                   reference_owner=None, qualified_owner=None, object_id=0):
    owner = b'\xa7cadText'+caption_string(caption)
    require(data.count(owner)==1, f'Expected one native PMI dimension {caption!r}')
    header = data.index(owner)+len(owner)
    fields = MAP_HEAD+short_string(subtype)+MAP_TAIL
    precision = header+len(fields)
    value = precision+1+len(VALUE)
    require(data.startswith(fields,header) and data.startswith(VALUE,precision+1) and data[precision]<=12,
            f'Unexpected native PMI scalar type on {caption!r}')
    suffix = b'\xa7dimText'+short_string(format_text)+b'\xa7dimType'+bytes((dimension_type,))+b'\xa8iDString'
    require(data.startswith(suffix,value+8), f'Unexpected native PMI dimension display kind on {caption!r}')
    reference = value+8+len(suffix)
    tag = data[reference]
    if 0xa0<=tag<0xc0:
        start,count = reference+1,tag-0xa0
    elif tag==0xd9:
        start,count = reference+2,data[reference+1]
    else:
        raise ValueError(f'Unexpected native PMI owner reference on {caption!r}')
    ref = data[start:start+count]
    local = f'<objID={object_id}>'.encode('ascii')
    configuration = local+b'<config Name=Default,ID=0><component Name='
    owner_matches = (ref in (reference_owner, qualified_owner) if reference_owner is not None else
                     ref == local or (ref.startswith(configuration) and ref.endswith(b'>')))
    require(owner_matches and data.startswith(INSTANCE,start+count), f'Unexpected native PMI dimension owner on {caption!r}')
    return value


def inspect_pmi(data):
    """Return the location and SI value of each owned Sketch3 caption."""
    require(len(data)==12288 and data.startswith(b"unqlite\xdb|'\x12"),
            'Unknown native counterbore PMI page format')
    result = {}
    for role,(label,display) in CAPTIONS.items():
        offset = caption_offset(data,label,display)
        value, = unpack_from('>d',data,offset)
        require(isfinite(value) and value>0, f'Invalid native PMI {role} dimension')
        result[role] = (offset,value)
    return result


def rewrite_pmi(data, values):
    """Update the supplied role values in metres without changing record lengths."""
    fields = inspect_pmi(data)
    require(values.keys()<=fields.keys(), 'Unknown native counterbore PMI dimension role')
    changed = bytearray(data)
    for role,value in values.items():
        require(isfinite(value) and value>0, f'Invalid requested PMI {role} dimension')
        pack_into('>d',changed,fields[role][0],value)
    result = bytes(changed)
    checked = inspect_pmi(result)
    require(checked=={role:(offset,values.get(role,value)) for role,(offset,value) in fields.items()},
            'The changed native PMI dimensions failed readback')
    return result
