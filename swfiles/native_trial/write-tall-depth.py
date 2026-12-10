# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the Tall blind Pad in the measured three-configuration native part."""

from math import hypot, isclose, isfinite
from pathlib import Path
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from
from zlib import compress


HERE = Path(__file__).resolve().parent
ARCHIVE = run_path(str(HERE / "standalone-feature-writer.py"))
GRAPH = run_path(str(HERE / "parasolid-13006-graph.py"))
FRAME = run_path(str(HERE / "assembly/write-longtravel-depth.py"))["frame_data"]
CONFIG = "Contents/Config-1"
MODEL_HEADER = CONFIG + "-ModelHeader"
HISTORY = CONFIG + "-ResolvedFeatures"
PARTITION = CONFIG + "-Partition"
LIGHTWEIGHT = CONFIG + "-LWDATA"
OBJECTS = "Contents/CnfgObjs"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"

# The initial Save As and two successive native Save3 layouts differ in
# archive-owned links before the same bounds and display records.
LAYOUTS = {
    (25144, 2853, 18149, 15688): 194,
    (25120, 2791, 18119, 15622): 210,
    (25120, 2823, 18119, 15622): 210,
    (25120, 2821, 18149, 15622): 210,
    (25120, 2853, 18149, 15820): 210,
}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def near(value, expected):
    return isclose(value, expected, rel_tol=0, abs_tol=2e-14)


def native_scope(data, config_parser, xml_parser):
    configurations = config_parser(data)
    require(tuple((slot, config.name, config.active) for slot, config in configurations.items()) ==
            ((0, "Default", False), (1, "Tall", True), (2, "Blank", False)),
            "Expected Default, active Tall and Blank native configuration slots")
    names, active, _, files = xml_parser(data, "swXmlContents/Features", "PART", expected_slots=(0, 1, 2))
    require(active == 1 and len(files) == 1 and tuple(item[0] for item in names.values()) ==
            ("Default", "Tall", "Blank"), "XML and binary configuration indexes disagree")
    for slot, config in configurations.items():
        expected = {34, 42} if slot == 2 else {34}
        require(config.features.keys() == expected and not config.features[34].suppressed
                and config.features[34].parameters.keys() == {"D1"}, "Unmeasured native feature overrides")
        if slot == 2:
            require(config.features[42].suppressed and not config.features[42].parameters,
                    "Blank has lost its Pocket suppression override")
        if slot != 1:
            require(near(config.features[34].parameters["D1"].value, .012), "A sibling Pad is not 12 mm")
    layout = LAYOUTS.get(tuple(len(data[key]) for key in (CONFIG, MODEL_HEADER, HISTORY, DISPLAY)))
    require(layout is not None and len(data[LIGHTWEIGHT]) == 1437, "Unmeasured Tall part record layout")
    return configurations[1].features[34].parameters["D1"], layout


def edit_words(payload, fields):
    result = bytearray(payload)
    for offset, before, after in fields:
        require(near(unpack_from("<d", payload, offset)[0], before), f"Unexpected driving value at native byte {offset}")
        pack_into("<d", result, offset, after)
    return bytes(result)


def bounds_fields(payload, start, before, after):
    expected = (.015, .010, before/2, .030, .020, before, 0, 0, 0, hypot(.015, .010, before/2))
    require(all(near(a, b) for a, b in zip(unpack_from("<10d", payload, start), expected, strict=True)),
            "Unmeasured Tall rectangular body bounds")
    return [(start + index*8, expected[index], value) for index, value in
            ((2, after/2), (5, after), (9, hypot(.015,.010,after/2)))]


def retarget_history(data, before, after, history_parser):
    names, scalars = history_parser(data)
    labels = {record.object_id: record.value for record in names if record.object_id is not None}
    require(all(labels.get(key) == label for key, label in
                ((26,"Sketch1"), (34,"Boss-Extrude1"), (35,"Sketch2"), (42,"Cut-Extrude1"))),
            "Unmeasured Tall native feature IDs")
    parameter = [record for record in scalars if record.object_id == 29 and record.offset == 14031]
    name_at = {record.offset: record.value for record in names}
    require(len(parameter) == 1 and name_at.get(parameter[0].name_offset) == "D1"
            and near(parameter[0].value, before), "Tall blind extrusion lost driving D1")
    return edit_words(data, [(offset, before, after) for offset in (14031,14102,14590,14614)] +
                      [(offset, -before, -after) for offset in (14428,14452)] +
                      [(offset, before/2, after/2) for offset in (4309,4879)])


def retarget_partition(xt, data, before, after, node_count):
    graph, _, delta_size = FRAME(xt, data)
    require(len(graph.nodes) == node_count and sum(node.kind == 14 for node in graph.nodes.values()) == 7,
            "The active Tall partition is not the measured seven-face solid")
    point_fields = {29:"pvec", 30:"pvec", 31:"centre", 50:"pvec", 51:"pvec"}
    corners = {(0.,0.), (0.,.020), (.030,0.), (.030,.020)}
    moved = {kind: 0 for kind in point_fields}
    coordinates = {}
    for identity, node in graph.nodes.items():
        field = point_fields.get(node.kind)
        if field is None:
            continue
        x,y,z = graph.value(node, field)
        if not near(z, before):
            continue
        if node.kind in (31,51):
            require(near(x,.015) and near(y,.010) and near(graph.value(node,"radius"),.003),
                    "Unmeasured top edge or cylindrical bore")
        else:
            require(any(near(x,px) and near(y,py) for px,py in corners), "Unmeasured upper corner")
        graph.set_value(node, field, [x,y,after])
        coordinates[identity] = (field, [x,y,after])
        moved[node.kind] += 1
    require(moved == {29:4,30:8,31:1,50:5,51:1}, "Upper native geometry aliases changed")
    expanded = graph.encode(xt)
    reopened = GRAPH["decode"](xt, expanded)
    require(reopened.encode(xt) == expanded and reopened.nodes.keys() == graph.nodes.keys()
            and all(reopened.value(reopened.nodes[identity],field) == point
                    for identity,(field,point) in coordinates.items()), "Edited partition failed typed read-back")
    packed = compress(expanded, 9)
    delta = data[len(data)-delta_size:]
    return pack("<I", len(packed)+32) + GRAPH["ZLB_GUID"] + pack("<II",len(expanded),len(packed)) + packed + bytes(8) + delta


def retarget_display(data, before, after):
    end = len(data)-863
    if len(data) == 15820:
        triangle_start, triangle_stop, vertex_start, vertex_stop = 6752,7341,11670,12295
        span_shift, tail_shift = 132,198
    else:
        triangle_start, triangle_stop, vertex_start, vertex_stop = 6744,7285,11472,12097
        span_shift, tail_shift = 0,0
    groups = (
        ((48,3226,4158,5090,6022,8344+span_shift,8368+span_shift,8392+span_shift,13410+tail_shift,13606+tail_shift,end),
         before, after),
        ((24,3202,4134,5066,5998,13386+tail_shift,end-24), before/2, after/2),
        ((80,end+32), hypot(.015,.010,before/2), hypot(.015,.010,after/2)),
        ((4190,6054), hypot(.015,before/2), hypot(.015,after/2)),
        ((3258,5122), hypot(.010,before/2), hypot(.010,after/2)),
    )
    result = bytearray(edit_words(data, [(offset, old, new) for offsets,old,new in groups for offset in offsets]))
    old_float, new_float = pack("<f", before), pack("<f", after)
    for offset in (2988,3000,3920,3932,4852,4864,5784,5796,
                   *range(triangle_start,triangle_stop,12),*range(vertex_start,vertex_stop,24)):
        require(data[offset:offset+4] == old_float, f"Unexpected drawing-cache vertex at native byte {offset}")
        result[offset:offset+4] = new_float
    return bytes(result)


def retarget_keywords(data, before, after):
    row = rb'(<Extrusion id="34" Name="Boss-Extrude1" Type="Boss-Extrude"><Dimension Name="D1">)([0-9.]+)(</Dimension>)'
    matches = list(re.finditer(row, data))
    require(len(matches) == 1 and matches[0][2] == f"{before/.0254:.2f}".encode(),
            "Tall keyword depth disagrees with the native parameter")
    return re.sub(row, lambda match: match[1] + f"{after/.0254:.2f}".encode() + match[3], data)


def write(archive, target, xt, config_parser, xml_parser, history_parser, depth_mm):
    data = {name: member.expanded for name, member in archive.streams.items()}
    parameter, node_count = native_scope(data, config_parser, xml_parser)
    before, after = parameter.value, depth_mm/1000
    require(isfinite(after) and .012 < after < .050, "Tall depth must be greater than 12 mm and less than 50 mm")
    if near(before, after):
        with target.open("xb") as output:
            output.write(archive.data)
        return
    config_box, header_box = len(data[CONFIG])-22702, len(data[MODEL_HEADER])-160
    header = edit_words(data[MODEL_HEADER], bounds_fields(data[MODEL_HEADER], header_box, before, after))
    lightweight = bounds_fields(data[LIGHTWEIGHT], 4, before, after)
    replacements = {
        OBJECTS: edit_words(data[OBJECTS], [(parameter.offset,before,after)]),
        CONFIG: edit_words(data[CONFIG], bounds_fields(data[CONFIG], config_box, before, after)),
        MODEL_HEADER: header,
        "Header2": header,
        HISTORY: retarget_history(data[HISTORY], before, after, history_parser),
        PARTITION: retarget_partition(xt, data[PARTITION], before, after, node_count),
        LIGHTWEIGHT: edit_words(data[LIGHTWEIGHT], lightweight + [(751,before/2,after/2),(1149,before/2,after/2)]),
        DISPLAY: retarget_display(data[DISPLAY], before, after),
        KEYWORDS: retarget_keywords(data[KEYWORDS], before, after),
    }
    result = ARCHIVE["rewrite_archive"](archive, replacements, relocate=True)
    parsed = ARCHIVE["parse_archive"](result)
    require(parsed.streams.keys() == data.keys() and all(member.expanded == replacements.get(name,data[name])
                for name,member in parsed.streams.items()), "Repacked Tall archive failed exact stream verification")
    parsed_data = {name: member.expanded for name, member in parsed.streams.items()}
    require(near(native_scope(parsed_data, config_parser, xml_parser)[0].value, after), "Tall override failed read-back")
    with target.open("xb") as output:
        output.write(result)
