# SPDX-License-Identifier: LGPL-2.1-or-later
"""Select a physically stored configuration of the four-slot 2016/2024 square tube."""
from struct import pack, pack_into, unpack_from

from .native_body_position import require
from .native_config_switch_records import declare, wide
from .native_configured_part_index import saved_part_index, _binary_rows
from .native_corner_mirror_labels import _declaration, _string
from .part_save_version import format_from_streams
from .sldtree.archive import read_classes, read_names

NAMES = ("100mm", "Default", "Default_New2", "Default_New3")
MANAGER = "Contents/CMgr"
ROSTER = "Contents/CMgrHdr2"
INDEX = "swXmlContents/Features"
DOCUMENT = "SwDocContentMgr/SwDocContentMgrInfo"


def _roster(data, rows, active, selected):
    out = bytearray(data)
    for slot in (active, selected):
        before = int(slot == active)
        prefix = pack("<I",before) + wide(rows[slot][0]) + pack("<II",slot,rows[slot][2])
        require(data.count(prefix) == 1, "Ambiguous tube configuration header")
        pack_into("<I",out,data.index(prefix),1-before)
    return bytes(out)


def _xml(data, active, selected):
    from xml.parsers import expat
    from .native_configured_cut_xml import ATTRIBUTE, CONFIG_PATH, START_TAG

    parser = expat.ParserCreate(namespace_separator="}")
    stack = []
    changes = []
    def start(tag, attributes):
        stack.append(tag)
        if tuple(stack) != CONFIG_PATH:
            return
        slot = int(attributes["swID"])
        require(slot in range(4) and attributes["swName"] == NAMES[slot], "Foreign tube XML configuration")
        if slot in (active,selected):
            tag = START_TAG.match(data,parser.CurrentByteIndex)
            require(tag is not None, "Missing native tube configuration tag")
            attr, = [f for f in ATTRIBUTE.finditer(tag[0]) if f["name"] == b"swMostRecentConfiguration"]
            before,after = (b"YES",b"NO") if slot == active else (b"NO",b"YES")
            a,b = attr.span("double" if attr["double"] is not None else "single")
            require(tag[0][a:b]==before, "The previous and selected tube configuration flags disagree")
            changes.append((tag.start()+a,tag.start()+b,after))
    def doctype(*args):
        raise ValueError("Unsupported native configuration XML document type")
    parser.StartElementHandler = start
    parser.EndElementHandler = lambda tag: stack.pop()
    parser.StartDoctypeDeclHandler = doctype
    parser.Parse(data,True)
    require(len(changes)==2,"Missing original or selected tube configuration")
    for a,b,value in sorted(changes,reverse=True):
        data = data[:a]+value+data[b:]
    return data


def _manager(data, rows, active, selected, version):
    first = declare(b"moPartConfiguration_c")+declare(b"moNodeName_c")
    alias = bytes.fromhex("03800580")
    visual, linked = declare(b"moVisualProperties_c"),declare(b"moLinkedAtomIdNode_c")
    va,la = bytes.fromhex("0780"),bytes.fromhex("0980")
    end_class = declare(b"moExtObject_c")
    require(data.startswith(declare(b"moConfigurationMgr_c"))
            and data.count(first)==data.count(end_class)==1, "Unexpected tube manager framing")
    start,end = data.index(first),data.index(end_class)
    require(start == (153 if version==9000 else 165), "Unknown native tube manager version")
    order = (active, *(i for i in range(4) if i != active))
    boundaries = []
    for rank,slot in enumerate(order):
        token = (first if rank==0 else alias)+wide(NAMES[slot])
        require(data.count(token,start,end)==1, "Unbound tube manager row")
        boundaries.append(data.index(token,start,end))
    require(boundaries==sorted(boundaries) and boundaries[0]==start,"Conflicting saved tube row order")
    footer = data[end-4:end]
    require(footer==pack("<I",6),"Unexpected native tube manager table footer")

    def suffix(rank, current):
        return (pack("<HIH",4,4,4) if rank==0 else b"")+(pack("<H",4) if rank==current else b"")
    normalized = {}
    for rank,slot in enumerate(order):
        begin = boundaries[rank]+len(first if rank==0 else alias)
        stop = boundaries[rank+1] if rank<3 else end-4
        trail = suffix(rank,active)
        require(data[stop-len(trail):stop]==trail,"Invalid tube manager row terminator")
        row = data[begin:stop-len(trail)]
        vtag,ltag = (visual,linked) if rank==0 else (va,la)
        at = len(wide(NAMES[slot]))+(20 if version==9000 else 24)
        require(row[at:at+len(vtag)]==vtag and row.count(ltag)==1,"Unknown configuration view or linked class")
        row = row.replace(ltag,la)
        row = bytearray(row[:at]+va+row[at+len(vtag):])
        pos = row.index(la)
        pad = (562 if slot==0 else 548) if version==9000 else (581 if slot==0 else 567)
        flag = pos-pad-8
        require(unpack_from("<III",row,flag)==(int(slot!=active),0,101)
                and unpack_from("<I",row,pos-(433 if version==9000 else 444))[0]==rows[slot][2],
                "The tube manager row does not describe this slot and revision")
        pack_into("<I",row,flag,int(slot!=selected))
        normalized[slot] = bytes(row),at,pos
    result = [data[:start]]
    for rank,slot in enumerate((selected, *(i for i in range(4) if i!=selected))):
        row,at,pos = normalized[slot]
        if rank==0:
            row = row[:pos]+linked+row[pos+len(la):]
            row = row[:at]+visual+row[at+len(va):]
        result.extend((first if rank==0 else alias,row,suffix(rank,selected)))
    result.extend((footer,data[end:]))
    return b"".join(result)


def _doc_content(data, active, selected, before, new_revision, old_head, new_head, legacy):
    roster = pack("<I",4)+b"".join(wide(name)+pack("<I",slot) for slot,name in enumerate(NAMES))
    after = b"\xff\xff\x00\x00\x0f\x00su_CStringArray"
    key = roster+wide(NAMES[active])+after
    require(data.startswith(declare(b"moBCModeInfo_c")) and data.count(key)==1,
            "Unrecognized saved document configuration")
    # The active slot's creation timestamp follows the selected name. A
    # separate active model revision immediately precedes the indexed flags.
    at = -100 if legacy else -180
    table_prefix = pack("<I",4)+wide(NAMES[0])
    old_date, new_date = old_head[at:at+4], new_head[at:at+4]
    old_key = key + bytes(2) + old_date + table_prefix
    require(data.count(old_key)==1, "Unrecognized native active configuration creation date")
    data = data.replace(old_key,roster+wide(NAMES[selected])+after+bytes(2)+new_date+table_prefix)
    old_tail = pack("<IIIII",1,1,101,1,before)+table_prefix
    require(data.count(old_tail)==1, "Unrecognized saved tube document revision")
    return data.replace(old_tail,pack("<IIIII",1,1,101,1,new_revision)+table_prefix)


def _legacy_model(streams, slot):
    model = streams[f"Contents/Config-{slot}"]
    classes = dict((name,offset) for offset,name in read_classes(model))
    a,b = classes["moHeader_c"],classes["moNodeName_c"]-8
    require(a==18 and model.startswith(declare(b"moPart_c")) and model[b:b+8]==pack("<II",0,9000),
            "Unexpected embedded 2016 tube model header")
    return model[a:b]


def _header_stamp(head, slot, created, legacy):
    pos=_declaration(head,b"moCStringHandle_c")
    _,a=_string(head,pos)
    _,end=_string(head,a+2)
    require(head[end:end+7]==b"\x02\x00\x00"+pack("<I",created),"Different tube header creation ID")
    pos=end+7
    for _ in range(1 if legacy else 3):
        empty,pos=_string(head,pos)
        require(empty=="","Unexpected linked tube header")
    pos+=1 if legacy else 2
    require(head[pos+4:pos+16]==pack("<IIi",1,0,-1),"Unknown tube header generation")
    name,pos=_string(head,pos+16)
    index,=unpack_from("<i",head,pos)
    require((name,index)==(NAMES[slot],slot) or slot==0 and (name,index)==("",-1),
            "Wrong stored tube header selected")
    revision,=unpack_from("<I",head,pos+(12 if legacy else 16))
    require(0<revision<0x7fffffff,"Missing tube model revision")
    return end,revision


def _legacy_global_header(streams, active, selected, created, rows):
    base=streams["Header2"]
    old,new=(_legacy_model(streams,i) for i in (active,selected))
    old_end,_=_header_stamp(old,active,created,True)
    new_end,_=_header_stamp(new,selected,created,True)
    end,_=_header_stamp(base,active,created,True)
    old_ext=_declaration(old,b"moExtObject_c")-len(declare(b"moExtObject_c"))-4
    new_ext=_declaration(new,b"moExtObject_c")-len(declare(b"moExtObject_c"))-4
    ext=_declaration(base,b"moExtObject_c")-len(declare(b"moExtObject_c"))-4
    require(old_ext==new_ext and
            old[:old_ext]+old[old_ext+4:old_end]==new[:new_ext]+new[new_ext+4:new_end]
            and unpack_from("<I",base,ext)[0]==rows[active][2]
            and unpack_from("<I",new,new_ext)[0]==rows[selected][2],
            "Stored 2016 native model headers have different document provenance")
    require(old[-96:-94]==new[-96:-94]==b"\x08\x80" and base[-96:-94]==b"\x06\x80",
            "Unexpected native 2016 header object alias")
    # The primary slot can retain a default-position envelope for each of its
    # siblings. The selected slot also stores its exact current extents in LWDATA.
    light=streams[f"Contents/Config-{selected}-LWDATA"]
    selected_tail=new[new_end:-96]+base[-96:-94]+new[-94:-80]+light[4:84]
    return base[:ext]+pack("<I",rows[selected][2])+base[ext+4:end]+selected_tail


def _legacy_active_config(streams, slot):
    from .native_tube_bounds import PLANE, VIEW_CLASS, _older_bounds

    prefix = f"Contents/Config-{slot}"
    config, light = streams[prefix], streams[prefix+"-LWDATA"]
    header = _legacy_model(streams, slot)
    box = 18 + len(header)-80
    extent = light[4:84]
    require(len(light)==1417 and light.startswith(VIEW_CLASS,92) and config.count(PLANE)==1,
            "Unknown legacy tube lightweight bounds")
    datum = config.index(PLANE)+52
    require(config[datum:datum+80]==extent and
            (header[-80:]==extent or _older_bounds(streams,slot,True,header[-80:])),
            "Unknown earlier bounds on the selected legacy tube")
    return config[:box] + extent + config[box+80:]


def _materialized_header(streams, slot):
    from .native_tube_bounds import PLANE, VIEW_CLASS, _header_box, _older_bounds

    prefix = f"Contents/Config-{slot}"
    header, config, light = (streams[prefix+tail] for tail in ("-ModelHeader", "", "-LWDATA"))
    loaded = b"\xff"*12 + pack("<17I", 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
    unvisited = b"\xff"*12 + bytes(68)
    require(header[-80:] in (loaded, unvisited) and light.startswith(VIEW_CLASS, 92)
            and config.count(PLANE) == 1, "Unrecognized stored tube activation state")
    at = _header_box(header, False, selected=header.endswith(loaded))
    box = config.index(PLANE)+52
    extent = light[4:84]
    require(extent == config[box:box+80] and (header[at:at+80] == extent or
            _older_bounds(streams, slot, False, header[at:at+80])),
            "Unrecognized stored bounds for this tube activation")
    return header[:at] + extent + loaded


def _check_pad_identity(streams, slots, legacy):
    manager = streams[MANAGER]
    tag = declare(b"suObList") + pack("<HII", 0, 1, 38)
    require(manager.count(tag) == 1, "Missing tube manager extrusion identity")
    at = manager.index(tag)+len(tag)
    stamp = manager[at:at+8]
    require(len(stamp) == 8 and stamp != bytes(8), "Missing tube Pad creation stamp")
    for slot in slots:
        history = streams[f"Contents/Config-{slot}-ResolvedFeatures"]
        owners = [n for n in read_names(history) if n.object_id in (23, 38)]
        require([(n.value, n.object_id) for n in owners] == [("Sketch1", 23), ("Boss-Extrude1", 38)],
                "Different tube sketch or Pad in selected configuration")
        at = owners[1].offset + (155 if legacy else 159)
        require(history[at-4:at+12] == b"\xff"*4 + stamp + pack("<I", 2),
                "The selected extrusion and the native tube manager have different identities")


def activate(streams, selected):
    """Return global active-model replacements. Omit stale display/preview members after packaging."""
    version = format_from_streams(streams)
    require(type(selected) is int and selected in range(4) and version in (9000,17000),"Unknown tube configuration selection")
    available = {i for i in range(4) if f"Contents/Config-{i}-Partition" in streams}
    configs,active,_ = saved_part_index(streams,available)
    require(selected in available and tuple(configs[i][0] for i in sorted(configs))==NAMES,
            "The selected tube configuration has no stored solid")
    if selected==active:
        return {}
    legacy = version==9000
    _check_pad_identity(streams, (active, selected), legacy)
    rows = _binary_rows(streams,legacy)
    stamps = streams["ModelStamps"]
    require(len(stamps)==12, "Unexpected tube document stamp framing")
    created,old_stamp,old_revision = unpack_from("<III",stamps)
    old_head = streams["Header2"]
    _,original_revision = _header_stamp(old_head,active,created,legacy)
    new_head = (_legacy_global_header(streams,active,selected,created,rows) if legacy
                else _materialized_header(streams, selected))
    _,new_revision = _header_stamp(new_head,selected,created,legacy)
    require(old_revision==original_revision,"Active native header and document generation disagree")
    update_stamp=f"_DL_VERSION_{version}/DLUpdateStamp"
    require(streams[update_stamp]==pack("<IH",old_stamp,0),"The original tube display stamp is stale")
    result={ROSTER:_roster(streams[ROSTER],rows,active,selected),
            INDEX:_xml(streams[INDEX],active,selected),
            MANAGER:_manager(streams[MANAGER],rows,active,selected,version),
            DOCUMENT:_doc_content(streams[DOCUMENT],active,selected,old_stamp,rows[selected][2],old_head,new_head,legacy),
            "Header2":new_head,"ModelStamps":pack("<III",created,rows[selected][2],new_revision),
            update_stamp:pack("<IH",rows[selected][2],0)}
    local_header = f"Contents/Config-{selected}-ModelHeader"
    if not legacy and new_head != streams[local_header]:
        result[local_header] = new_head
    if legacy:
        local_key = f"Contents/Config-{selected}"
        local_config = _legacy_active_config(streams, selected)
        if local_config != streams[local_key]:
            result[local_key] = local_config
    _,recovered,_ = saved_part_index({**streams,**result},available)
    require(recovered==selected, "Saved tube configuration activation did not round trip")
    return result
