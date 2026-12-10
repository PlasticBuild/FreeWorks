# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the measured 2016/2024 metadata of the two concentric blind Pads."""
from decimal import Decimal, ROUND_HALF_UP
from math import hypot, isclose, isfinite
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring

from .native_body_position import CONFIG, HEADER, KEYWORDS, LIGHTWEIGHT, require
from .native_counterbore_pmi import PMI, caption_offset, caption_string
from .native_formed_recipient_metadata import HEADER_BOX_PREFIX, HEADER_BOX_SUFFIX, HEADER_CLASS, PLANE, VIEW_CLASS
from .native_obround_bore_save import _length_format
from .native_patterned_cut_depth_bounds import patch_box, solid_box, view_boxes
from .native_patterned_pmi import read_hash_rows
from .sldtree.archive import read_classes


_DRIVERS = (("Sketch", 23, "Sketch1", 12), ("Extrusion", 32, "Boss-Extrude1", 13),
            ("Sketch", 33, "Sketch2", 16), ("Extrusion", 42, "Boss-Extrude2", 0))


def _model_bounds(values_mm):
    require(len(values_mm) == 4 and all(isfinite(n) and n > 0 for n in values_mm)
            and values_mm[0] > values_mm[2], "Expected two concentric Pads with a smaller upper cylinder")
    outer, lower, _, upper = values_mm
    radius, height = outer / 2000, lower / 1000 + upper / 1000
    top, front, right, z_limits = view_boxes(radius, height)
    # The view diagonal is calculated from the rounded displayed high and low
    # coordinates. The separate signed datum extent is calculated from height.
    diagonal = hypot(top[3], (front[5]-front[8])/2)
    front, right = (*front[:9],diagonal), (*right[:9],diagonal)
    x_limits = (top[3], -top[3])
    return (solid_box(radius, height), top, front, right, x_limits + x_limits,
            x_limits + z_limits, z_limits + x_limits)


def _keyword_dimensions(data, before, after):
    require(data.startswith(b'\x86<?xml '), "Unrecognized stepped-Pad keyword index")
    root = fromstring(data[1:])
    expected = {(tag,str(owner_id)) for tag,owner_id,_,_ in _DRIVERS}
    require(root.tag == 'Keywords' and root.get('Name')
            and {(row.tag,row.get('id')) for row in root if len(row)} == expected,
            "The configuration has a different indexed feature and dimension roster")
    def formatted(value):
        # Native model units are millimetres with two decimal places.
        rounded = Decimal(str(value)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
        return format(rounded.normalize(), 'f').encode('ascii')
    edits = []
    for (tag, owner_id, name, _), old, new in zip(_DRIVERS, before, after, strict=True):
        rows = [row for row in root if row.tag == tag and row.get('id') == str(owner_id)]
        require(len(rows) == 1 and rows[0].get('Name') == name and len(rows[0]) == 1
                and rows[0][0].tag == 'Dimension' and rows[0][0].get('Name') == 'D1',
                "The keyword D1 belongs to another sketch or Pad")
        prefix = b'&lt;MOD-DIAM&gt;' if tag == 'Sketch' else b''
        old_text, new_text = prefix + formatted(old), prefix + formatted(new)
        start_tag = f'<{tag} id="{owner_id}" Name="{name}"'.encode()
        require(data.count(start_tag) == 1, "Ambiguous stepped-Pad XML owner")
        start = data.index(start_tag)
        end = data.index(f'</{tag}>'.encode(), start)
        marker = b'<Dimension Name="D1">'
        item = marker + old_text + b'</Dimension>'
        require(data.count(item,start,end) == 1, "The keyword value differs from the native D1 owner")
        at = data.index(item,start,end) + len(marker)
        edits.append((at,at+len(old_text),new_text))
    for start,end,text in sorted(edits,reverse=True):
        data=data[:start] + text + data[end:]
    return data,root.get('Name')


def _pmi(data, stem, before, after):
    result = bytearray(data)
    rows = read_hash_rows(data)
    require(len(rows) == len(_DRIVERS), "Expected four native stepped-Pad PMI records")
    for (tag, _, name, object_id), old, new in zip(_DRIVERS, before, after, strict=True):
        circle = tag == 'Sketch'
        local = f'<objID={object_id}>'.encode()
        qualified = local + b'<config Name=Default,ID=0><component Name=' + (stem+'.SLDPRT>').encode()
        caption = ('D1@'+name).encode()
        marker = b'\xa7cadText'+caption_string(caption)
        owned = [row for _,row in rows if marker in row]
        require(len(owned)==1 and data.count(owned[0])==1, "Missing or ambiguous live stepped-Pad annotation")
        offset = caption_offset(owned[0],caption,b'<MOD-DIAM><DIM>' if circle else b'<DIM>',
                                b'Diameter' if circle else b'Linear',dimension_type=0 if circle else 1,
                                object_id=object_id,reference_owner=local,qualified_owner=qualified)
        at = data.index(owned[0])+offset
        require(isclose(unpack_from('>d',data,at)[0],old/1000,rel_tol=0,abs_tol=2e-14),
                "A stored D1 annotation differs from its native driver")
        if old != new:
            pack_into('>d',result,at,new/1000)
    return bytes(result)


def rewrite_caches(streams, *, before_mm, after_mm):
    """Return only changed streams. The four inputs are lower Ø/length, upper Ø/length in mm."""
    old, new = _model_bounds(before_mm), _model_bounds(after_mm)
    legacy = HEADER not in streams
    version = 9000 if legacy else 17000
    light, config, header = (streams[k] for k in (LIGHTWEIGHT,CONFIG,'Header2'))
    stamp = f'_DL_VERSION_{version}/DLUpdateStamp'
    require(stamp in streams and len(light) == (2253 if legacy else 2273) and light.startswith(VIEW_CLASS,92)
            and light[:4] == streams[stamp][:4] == streams['ModelStamps'][4:8]
            and header.startswith(HEADER_CLASS) and (PMI in streams) != legacy,
            "Unsupported stepped-Pad display, version or header roster")
    require(_length_format(config,read_classes(config)) == (.001,2), "Unknown stepped-Pad display unit or precision")
    header_at = len(header) - (80 if legacy else 160)
    require(header[header_at-len(HEADER_BOX_PREFIX):header_at] == HEADER_BOX_PREFIX
            and (legacy or (header == streams[HEADER] and header.startswith(HEADER_BOX_SUFFIX,header_at+80))),
            "The two model bounds headers disagree")
    require(config.count(PLANE) == 1, "Ambiguous native configuration bounds")
    config_at = config.index(PLANE) + 52
    require(config[config_at-8:config_at] == bytes(7)+b'\x01'
            and config[config_at:config_at+80] == header[header_at:header_at+80] == light[4:84],
            "The stepped-Pad model bounds disagree across streams")
    updated_light, updated_config, updated_header = map(bytearray, (light,config,header))
    patch_box(updated_header,header_at,old[0],new[0])
    patch_box(updated_config,config_at,old[0],new[0])
    if legacy:
        # 2016 kept a second header inside Config-0, immediately before its version and node-name record.
        names = [at for at, label in read_classes(config) if label == 'moNodeName_c']
        require(len(names) == 1, "Ambiguous original 2016 configuration header")
        early = names[0]-88
        prefix = b'\x08\x80'+bytes(10)+b'\x01\0\0\0'
        require(config[early-len(prefix):early] == prefix and config[early+80:names[0]] == pack('<II',0,9000)
                and config[early:early+80] == light[4:84], "The duplicated 2016 bounds disagree")
        patch_box(updated_config,early,old[0],new[0])
    patch_box(updated_light,4,old[0],new[0])
    bias = 12 if legacy else 0
    for slot, offset in enumerate((341,735,1133,545,939,1337),1):
        patch_box(updated_light,offset-bias,old[slot],new[slot])
    keywords,stem = _keyword_dimensions(streams[KEYWORDS],before_mm,after_mm)
    result = {LIGHTWEIGHT:bytes(updated_light), CONFIG:bytes(updated_config),
              'Header2':bytes(updated_header), KEYWORDS:keywords}
    if not legacy:
        result[HEADER] = result['Header2']
        result[PMI] = _pmi(streams[PMI],stem,before_mm,after_mm)
    return {name:data for name,data in result.items() if data != streams[name]}


def rewrite_datum_views(history, names, version, before_mm, after_mm, *, output):
    """Compose five native datum view records with other same-length history edits."""
    require(version in (9000,17000) and len(history)==len(output), "Unknown stepped-Pad plane history framing")
    old, new = _model_bounds(before_mm), _model_bounds(after_mm)
    planes = {2:"Front Plane",3:"Top Plane",4:"Right Plane",44:"Plane1",47:"Plane2"}
    subjects = [n for n in names if n.object_id in planes]
    require([(n.object_id,n.value) for n in subjects] == list(planes.items()), "The original five datum owners changed")
    origin = {n.object_id:n.offset for n in subjects}
    legacy = version==9000
    alias = b'\x4f\x80' if legacy else b'\x04\x80'
    for n in subjects:
        name = n.value.encode("utf-16-le")
        prefix = alias + b'\xff\xfe\xff' + bytes([len(n.value)]) + name + bytes(7) + b'\xc0' + pack('<I',n.object_id)
        require(history.startswith(prefix,n.offset), "The saved plane record changed native ownership")
    out = bytearray(output)
    def edit(start, before, after):
        end = start+8*len(before)
        require(out[start:end]==history[start:end],"The plane view overlaps another history edit")
        patch_box(out,start,before,after)
    def fields(boxes):
        tight,_,xz,_,xy_limits,xz_limits,yz_limits=boxes
        width=xy_limits[0]
        return (((-width,width,0.),xy_limits,(0.,0.,0.)),
                ((-width,0.,xz[8]),xz_limits,(0.,0.,tight[2])),
                ((0.,width,xz[5]),yz_limits,(0.,0.,tight[2])))
    old_fields,new_fields=fields(old),fields(new)
    anchor_bias,rect_bias = (12,16) if legacy else (0,0)
    for owner,anchor,rect in ((2,287,434),(3,283,477),(4,287,481)):
        corner=origin[owner]+anchor-anchor_bias
        at=origin[owner]+rect-rect_bias
        require(history[at-16:at]==bytes.fromhex('00000000000000000000000000f03f00')
                and history[at+32:at+47]==bytes.fromhex('000000000000fcfffffffcffffff00'),
                "Unknown principal datum frame")
        for offset,a,b in zip((corner,at,at+47),old_fields[owner-2],new_fields[owner-2],strict=True):
            edit(offset,a,b)
    # Captured SOLIDWORKS edits keep one generation of the two parent views
    # inside the coincident daughter planes, independently of their LW extents.
    p=origin[44]+826-(74 if legacy else 0)
    q=origin[47]+701-(74 if legacy else 0)
    prefix = bytes.fromhex('00000000282300000000000000000000' if legacy else '000000000000000000000000ffffffff')
    for at,normal in ((p,(0.,1.,0.)),(q,(1.,0.,0.))):
        require(history[at-16:at]==prefix and unpack_from('<6d',history,at+32)==(0.,0.,0.,*normal),
                "The coincident plane has a different support or display frame")
    w,neg_w,z,neg_z=unpack_from('<4d',history,p)
    other=unpack_from('<4d',history,q)
    require(isfinite(w) and isfinite(z) and w>0 and z>0 and (neg_w,neg_z)==(-w,-z)
            and other==(z,-z,w,-w),"The two coincident planes disagree about the saved parent extents")
    if before_mm != after_mm:
        edit(p,(w,-w,z,-z),old[5])
        edit(q,other,old[6])
    return bytes(out)
