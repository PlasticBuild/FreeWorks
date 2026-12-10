"""Author the archive, configuration and solid of the measured through-cut layout."""

from dataclasses import dataclass, replace
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into
from xml.etree import ElementTree as XML
from zlib import compress


HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
STRUCTURE = HERE.parent
CORE_DIR = WORK / "source-less-native-structure"
CORE = run_path(str(CORE_DIR / "write-cylinder-core.py"))
MANAGER = run_path(str(CORE_DIR / "config-manager.py"))
HEADER = run_path(str(CORE_DIR / "model-header-branch/model-header.py"))
CARRIER = run_path(str(CORE_DIR / "carrier-branch/carrier-controls.py"))
BODY = run_path(str(STRUCTURE / "config/part-records.py"))
DETAIL = run_path(str(STRUCTURE / "config/detailing-records.py"))
VIEWS = run_path(str(STRUCTURE / "config-tail/encode-tail.py"))
SOLID = run_path(str(WORK / "generate-parasolid-13006-drilled-cylinder.py"))
API = CARRIER["API"]


@dataclass(frozen=True)
class Cut:
    outer_radius: float = 24.0
    depth: float = 16.0
    hole_x: float = 5.0
    hole_y: float = 0.0
    hole_radius: float = 4.0
    first_sketch_id: int = 26
    boss_id: int = 32
    cut_sketch_id: int = 33
    cut_id: int = 40
    base_body: int = 101
    result_body: int = 102
    body_match: int = 1605


def configuration(title, cut):
    previous = BODY["RolledBackBody"](cut.base_body, cut.boss_id)
    identity = BODY["PartIdentity"](title, cut.result_body, cut.cut_id, cut.body_match, 107, (previous,))
    styles = DETAIL["encode_defaults"](STRUCTURE / "config/default-drafting-records.json")
    view = VIEWS["Settings"](prior_atom_count=1, next_body_id=cut.base_body, has_front_annotation=False)
    ending = styles + VIEWS["encode"](view)
    return BODY["prefix"](identity, len(ending)) + ending


def body_links(body_ids, *, newest_first):
    edges = tuple((current, previous) for previous, current in zip(body_ids, body_ids[1:]))
    order = reversed(edges) if newest_first else edges
    return pack("<I", len(edges)) + b"".join(pack("<2I", *edge) for edge in order)


def body_membership(chronology):
    body_ids = tuple(body for body, _ in chronology)
    result = bytearray(pack("<2I", len(body_ids), body_ids[0]))
    for index, (body, producer) in enumerate(chronology):
        result.extend(MANAGER["class_tag"]("moLinkedAtomIdNode_c") if index == 0 else pack("<H", 0x8009))
        result.extend(pack("<IHIH", body, 1, producer, 0))
        direct_parent = body_ids[index - 1:index] if index else ()
        direct_child = body_ids[index + 1:index + 2]
        for relation in (direct_parent, direct_child, body_ids[:index], body_ids[index + 1:]):
            result.extend(pack("<I", len(relation)))
            result.extend(b"".join(pack("<IH", linked, 0) for linked in relation))
        result.extend(pack("<I", next(iter(direct_child), 0)))
    result.extend(bytes(8) + body_links(body_ids, newest_first=False))
    result.extend(MANAGER["layout"](104, (
        (0, "I", 2), (18, "2I", 1, 0xffffffff), (70, "d", -1.0),
        (96, "2I", 0xffffffff, len(body_ids)),
    )))
    result.extend(b"".join(pack("<2I", body, 0) for body in reversed(body_ids)))
    result.extend(pack("<8x2I8xHIHHI", 0xffffffff, 0xffffffff, 4, 1, 1, 4, 1))
    return bytes(result)


def model_manager(title, chronology, *, document_time=MANAGER["DOCUMENT_TIME"]):
    body_ids = tuple(body for body, _ in chronology)
    config = MANAGER["Configuration"](title, body_id=body_ids[0], producer_id=chronology[-1][1],
                                      document_time=document_time)
    tag = MANAGER["class_tag"]("moLinkedAtomIdNode_c")
    retail = MANAGER["encode"](config)
    head_end = retail.index(tag) - 8
    # Register the rollback body roster and its producer chain.
    roster = pack("<I", len(body_ids)) + b"".join(pack("<2I", body, 0) for body in body_ids)
    head = retail[:head_end - 52] + roster + bytes(4) + body_links(body_ids, newest_first=True) + bytes(32)
    owner = MANAGER["source_reference"](config)
    extra_atoms = len(body_ids) - 1
    later_handle = owner.index(pack("<H", 0x800d), len(MANAGER["class_tag"]("moExtObject_c")))
    owner = owner[:later_handle] + pack("<H", 0x800d + extra_atoms) + owner[later_handle + 2:]
    log_begin = owner.index(MANAGER["class_tag"]("suObList")) + len(MANAGER["class_tag"]("suObList"))
    log_end = log_begin + 18
    stamps = pack("<HI", 0, len(chronology))
    for index, (_, producer) in enumerate(reversed(chronology)):
        stamps += pack("<3I", producer, 31293197, 80820577 if index else 80860593)
    ending = bytearray(owner[log_end:])
    if ending[20:22] != pack("<H", 0x8010):
        raise ValueError("Unexpected source-reference class order")
    pack_into("<H", ending, 20, 0x8010 + extra_atoms)
    return head + body_membership(chronology) + owner[:log_begin] + stamps + ending


def manager_with_rollback(title, cut):
    return model_manager(title, ((cut.base_body, cut.boss_id), (cut.result_body, cut.cut_id)))


def model_header(title, cut):
    header = HEADER["cylinder_header"](f"{title}.SLDPRT", "FreeWorks", cut.outer_radius, cut.depth)
    root_log = (*header.log[:-2], replace(header.log[-2], object_id=cut.first_sketch_id),
                replace(header.log[-1], object_id=cut.boss_id))
    creation = HEADER["Stamp"](HEADER["Event"].CREATED, HEADER["FEATURE_TIME"])
    log = (*root_log, HEADER["ObjectLog"](cut.cut_sketch_id, "Sketch2", (creation,)),
           HEADER["ObjectLog"](cut.cut_id, "Cut-Extrude1", (creation,)))
    return HEADER["encode"](replace(header, log=log, next_object_id=cut.cut_id + 1))


def keywords(title, cut):
    initial = CARRIER["generate_keywords"](f"{title}.SLDPRT", cut.outer_radius, cut.depth)
    root = XML.fromstring(initial[1:])
    boss = root.find("Extrusion[@Name='Boss-Extrude1']")
    boss.set("id", str(cut.boss_id))
    opening = XML.Element("Extrusion", id=str(cut.cut_id), Name="Cut-Extrude1",
                          Dissectable="true", DissectableChildren=str(cut.cut_sketch_id), DissectableRoot="true")
    root.insert(2, opening)
    sketch = root.find("Sketch[@Name='Sketch1']")
    sketch.set("id", str(cut.first_sketch_id))
    sketch.remove(sketch.find("Dimension"))
    root.insert(len(root) - 1, XML.Element("Sketch", id=str(cut.cut_sketch_id), Name="Sketch2", Dissectable="true"))
    return CARRIER["xml_stream"](root, b"\x86")


def geometry_frame(cut, schema):
    xt = SOLID["GRAPH"]["load_xt"](schema)
    _, solid = SOLID["generate_partition"](xt, cut.outer_radius, cut.depth,
                                          [SOLID["Hole"](cut.hole_x, cut.hole_y, cut.hole_radius)])
    compressed = compress(solid, 9)
    return (pack("<I", len(compressed) + 32) + CORE["PARTITION_MARKER"]
            + pack("<II", len(solid), len(compressed)) + compressed + bytes(8))


def generate_metadata(title, cut, schema, history):
    """Create all streams except the caller-supplied editable history."""
    if not isinstance(history, bytes) or not history.startswith(pack("<IH", 110, 21)):
        raise ValueError("Expected resolved-feature history with the two-body object map")
    streams = CORE["assemble_payloads"](title, cut.outer_radius, cut.depth, schema, configuration(title, cut), history)
    streams.update({
        "Contents/CMgr": manager_with_rollback(title, cut),
        "Contents/Config-0-ModelHeader": model_header(title, cut),
        "Contents/Config-0-Partition": geometry_frame(cut, schema),
        CARRIER["KEYWORDS_STREAM"]: keywords(title, cut),
    })
    return streams


def write(output, cut, schema, history):
    streams = generate_metadata(output.stem, cut, schema, history)
    CORE["write_part"](output, cut.outer_radius, cut.depth, streams)
