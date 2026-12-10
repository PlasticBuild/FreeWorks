"""Write an editable version-17000 cylindrical boss, cut, and top outer fillet."""

from argparse import ArgumentParser
from dataclasses import replace
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into
from xml.etree import ElementTree as XML
from zlib import compress
import sys


HERE = Path(__file__).resolve().parent
STRUCTURE = HERE.parent
BASE = run_path(str(STRUCTURE / "cut-core" / "assemble-cut.py"))
HISTORY = run_path(str(HERE / "encode-fillet-prefix.py"))
GEOMETRY = run_path(str(HERE / "generate-rounded-cylinder.py"))
BODY, VIEWS, DETAIL = BASE["BODY"], BASE["VIEWS"], BASE["DETAIL"]
MANAGER, HEADER, CORE, CARRIER = (BASE[key] for key in ("MANAGER", "HEADER", "CORE", "CARRIER"))
FILLET_ID = HISTORY["FILLET"]["FILLET_ID"]
BODY_MATCH = 0x058a


def configuration(title, cut):
    previous = BODY["RolledBackBody"](cut.base_body, cut.boss_id)
    part = BODY["PartIdentity"](title, cut.result_body, FILLET_ID, BODY_MATCH, 106, (previous,))
    drawing_styles = DETAIL["encode_defaults"](STRUCTURE / "config/default-drafting-records.json")
    view = VIEWS["Settings"](prior_atom_count=1, next_body_id=cut.base_body, has_front_annotation=False)
    ending = drawing_styles + VIEWS["encode"](view)
    root = BODY["prefix"](part, len(ending))
    marker = BODY["class_tag"]("moAtom_c")
    first = root.index(marker) + len(marker)
    second = first + 88
    active = bytearray(root[first:first + 86])
    # The blend modifies the cut's body in place. Its atom records both producers.
    pack_into("<I", active, 46, cut.cut_id)
    previous = root[second:second + 86]
    return root[:first] + previous + root[first + 86:second] + active + root[second + 86:] + ending


def manager_owner(title):
    wide, tag = MANAGER["wide"], MANAGER["class_tag"]
    empty = wide("")
    self_path = tag("moExtObject_c") + tag("moCStringHandle_c") + wide(f"{title}.SLDPRT")
    self_label = pack("<H", 0x800e) + wide(title)
    state = pack("<HBI", 2, 0, 0x6b0a7845) + empty * 3
    config = wide("Default") + bytes(16)
    reference = pack("<3H", 0x800c, 0x000f, 0x0010) + state + pack("<6xI4xI", 1, 1)
    return (self_path + self_label + state + pack("<H16x", 0x0800) + config
            + reference + config + bytes(4) + empty + bytes(4))


def model_manager(title, cut):
    root, result = cut.base_body, cut.result_body
    managed = BASE["model_manager"](title, ((root, cut.boss_id), (result, cut.cut_id)))
    member_kind = MANAGER["class_tag"]("moLinkedAtomIdNode_c")
    member_start = managed.index(member_kind) - 8
    flags = pack("<4sI2H4s2I", MANAGER["wide"](""), 0xffffffff, 0x0180, 0x8040,
                 MANAGER["wide"](""), cut.cut_id, 134)
    head = managed[:member_start]
    context = head.index(flags) + len(flags) - 8
    # The current configuration's display state points at the fillet, while the body roster
    # keeps Cut-Extrude first and then references the modifying Fillet feature.
    head = head[:context] + pack("<2I", FILLET_ID, 146) + head[context + 8:]
    owner_start = managed.index(MANAGER["class_tag"]("moExtObject_c"), member_start)
    members = bytearray(managed[member_start:owner_start])
    active_node = members.index(pack("<HIHIH", 0x8009, result, 1, cut.cut_id, 0))
    insertion = active_node + 12
    members[insertion:insertion + 2] = pack("<HI", 1, FILLET_ID)
    # Match the atom roster to the order in the document's active configuration.
    pack_into("<I", members, 252, root)
    pack_into("<I", members, 260, result)
    pack_into("<I", members, len(members) - 4, 2)

    list_kind = MANAGER["class_tag"]("suObList")
    old_log = managed.index(list_kind, owner_start) + len(list_kind)
    rest = bytearray(managed[old_log + 30:])
    pack_into("<H", rest, 20, 0x8012)
    high = HISTORY["FILETIME_HIGH"]
    log = pack("<HI9I", 0, 3, cut.cut_id, high, 0x9ea94f71,
               FILLET_ID, high, 0x9ea99e21, cut.boss_id, high, 0x9ea9009e)
    return head + members + manager_owner(title) + list_kind + log + rest


def model_header(title, cut):
    source = HEADER["cylinder_header"](f"{title}.SLDPRT", "FreeWorks", cut.outer_radius, cut.depth)
    document_time = 0x6b0a7845
    boss_time = HISTORY["FILLET"]["BOSS_TIME"]
    blend_time = HISTORY["FILLET"]["FILLET_TIME"]
    log = []
    for record in source.log:
        when = document_time if 17 <= record.object_id < cut.first_sketch_id else boss_time
        stamps = tuple(replace(stamp, time=when) for stamp in record.stamps) if record.object_id >= 17 else record.stamps
        object_id = cut.boss_id if record.object_id == source.log[-1].object_id else record.object_id
        log.append(replace(record, object_id=object_id, stamps=stamps))
    event = HEADER["Event"]
    created = (HEADER["Stamp"](event.CREATED, blend_time),)
    modified = (*created, HEADER["Stamp"](event.MODIFIED, blend_time))
    log.extend((HEADER["ObjectLog"](cut.cut_sketch_id, "Sketch2", modified),
                HEADER["ObjectLog"](cut.cut_id, "Cut-Extrude1", created),
                HEADER["ObjectLog"](FILLET_ID, "Fillet1", created)))
    snapshot = 0x6b0a8d9d
    header = replace(source, log=tuple(log), next_object_id=FILLET_ID + 1, revision=146,
                     document_time=document_time, snapshot_time=snapshot)
    result = bytearray(HEADER["encode"](header))
    state = result.index(MANAGER["wide"]("Default"), result.index(b"moExtObject_c"))
    pack_into("<I", result, state + 34, 119)
    pack_into("<I", result, state + 72, snapshot - 1)
    return bytes(result)


def keyword_stream(title, cut, radius):
    root = XML.fromstring(BASE["keywords"](title, cut)[1:])
    fillet = XML.SubElement(root, "Feature", id=str(FILLET_ID), Name="Fillet1", Type="Fillet")
    XML.SubElement(fillet, "Dimension", Name="D1").text = f"R{radius / 25.4:.2f}"
    return CARRIER["xml_stream"](root, b"\x86")


def partition(cut, radius, schema):
    xt = GEOMETRY["GRAPH"]["load_xt"](schema)
    holes = [GEOMETRY["HOLE"](cut.hole_x, cut.hole_y, cut.hole_radius)]
    _, solid = GEOMETRY["generate_partition"](xt, cut.outer_radius, cut.depth, radius, holes)
    payload = compress(solid, 9)
    return (pack("<I", len(payload) + 32) + CORE["PARTITION_MARKER"]
            + pack("<II", len(solid), len(payload)) + payload + bytes(8))


def write(output, schema, outer_radius, depth, hole_x, hole_y, hole_radius, radius):
    output, schema = Path(output), Path(schema)
    cut = BASE["Cut"](outer_radius, depth, hole_x, hole_y, hole_radius)
    dimensions = (outer_radius, depth, hole_x, hole_y, hole_radius, radius)
    title = output.stem
    history = HISTORY["feature_history"](output.name, title, *(value / 1000 for value in dimensions))
    streams = CORE["assemble_payloads"](title, outer_radius, depth, schema, configuration(title, cut), history)
    streams.update({"Contents/CMgr": model_manager(title, cut),
                    "Contents/Config-0-ModelHeader": model_header(title, cut),
                    "Contents/Config-0-Partition": partition(cut, radius, schema),
                    CARRIER["KEYWORDS_STREAM"]: keyword_stream(title, cut, radius)})
    CORE["write_part"](output, outer_radius, depth, streams)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("output", "schema"):
        parser.add_argument(name, type=Path)
    for name in ("outer_radius", "depth", "hole_x", "hole_y", "hole_radius", "radius"):
        parser.add_argument(name, type=float)
    sys.addaudithook(GEOMETRY["CYLINDER"]["block_cad_sources"])
    write(**vars(parser.parse_args()))
