# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the owned result records of the measured 2024 Split layout."""

from collections import Counter
from struct import pack, pack_into, unpack_from

from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, short_string
from .native_patterned_cut_radius_rollback import frame, frames
from .native_straight_weldment_save import near, set_words
from .native_supporting_formats.iso_pipe_profile import require
from .native_weldment_frame_save import displayed
from .sldtree.archive import read_names


LIGHT = "Contents/Config-0-LWDATA"
PLANE_PMI = (b"\xa7cadText" + short_string(b"D1@Plane-Split") + MAP_HEAD + short_string(b"Linear")
             + MAP_TAIL + b"\x02" + VALUE)
PMI_TAIL = b"\xa7dimText\xa5<DIM>\xa7dimType\x01\xa8iDString\xa9<objID=0>"
PLANE_KEYWORD = b'<Feature id="35" Name="Plane-Split" Type="Plane"><Dimension Name="D1">'
KEYWORD_END = b"</Dimension>"


def datum_records(history, chamfer_id):
    split_id, measured_width = (41, 2705) if chamfer_id == 44 else (36, 2358)
    measured = {35: "Plane-Split", split_id: "Split-Block", chamfer_id: "Chamfer-Left"}
    named = [row for row in read_names(history) if row.object_id in measured and row.value == measured[row.object_id]]
    require([row.object_id for row in named] == list(measured), "Native datum, Split and chamfer ownership changed")
    datum, split, chamfer = (row.offset for row in named)
    require(split - datum == 2708 and chamfer - split == measured_width, "The native Split record boundaries changed")
    return datum, split, unpack_from("<d", history, datum + 1644)[0]


def plane_streams(history, light, pmi, keywords, datum, split, old, new):
    coordinates = [(datum + i, old, new) for i in (287, 349, 1644, 1675, 2203, 2227)]
    coordinates.extend((datum + i, -old, -new) for i in (486, 1872, 2033, 2057))
    coordinates.extend(((split + 916, old, new), (split + 1053, -old, -new),
                        (split + 1831, (.1 + old) / 2, (.1 + new) / 2), (split + 2239, old / 2, new / 2)))
    history = set_words(history, coordinates)
    light = set_words(light, [(i, old, new) for i in (1483, 1531, 1555, 1579)] + [(1707, -old, -new)])
    require(pmi.count(PLANE_PMI) == 1, "Expected one native Split datum PMI dimension")
    at = pmi.index(PLANE_PMI) + len(PLANE_PMI)
    require(pmi.startswith(PMI_TAIL, at + 8) and near(unpack_from(">d", pmi, at)[0], old),
            "The Split datum PMI differs from the original offset")
    pmi = bytearray(pmi)
    pack_into(">d", pmi, at, new)
    previous = PLANE_KEYWORD + displayed(old) + KEYWORD_END
    require(keywords.count(previous) == 1, "Expected one native Split datum keyword dimension")
    return history, light, bytes(pmi), keywords.replace(previous, PLANE_KEYWORD + displayed(new) + KEYWORD_END)


def move_partition(payload, codec, xt, old, new):
    sections = frames(payload, variable=True)
    require(len(sections) == 2, "The native Split needs its original rollback geometry")
    primary, rollback = (item[2] for item in sections)
    graph = codec["decode"](xt, primary)
    require(graph.schema_name == "SCH_3501256_35102_13006" and graph.encode(xt) == primary
            and sum(node.kind == 14 for node in graph.nodes.values()) == 13,
            "Unexpected analytic native Split body data")
    moved = Counter()
    surfaces = Counter()
    for node in graph.nodes.values():
        if node.kind not in (29, 30, 50):
            continue
        x, y, z = graph.value(node, "pvec")
        if near(x, old):
            require(any(near(y, value) for value in (0., .060)) and any(near(z, value) for value in (0., .020)),
                    "Native Split coordinate is outside the measured cut faces")
            if node.kind == 50:
                owner = graph.nodes[graph.value(node, "owner").target]
                require(graph.value(node, "normal") == [1., 0., 0.] and near(y, 0.) and near(z, 0.),
                        "The stored native cutting surfaces disagree with the datum")
                surfaces[owner.kind] += 1
            graph.set_value(node, "pvec", [new, y, z])
            moved[node.kind] += 1
    require(moved in ({29: 8, 30: 8, 50: 2}, {29: 8, 30: 8, 50: 3}),
            "Native Split cut faces have ambiguous point or surface ownership")
    require(surfaces in ({14: 2}, {14: 2, 101: 1}), "The cut plane owners differ from the native Split layout")
    marker = b"\x2b" + pack(">6d", old, 0., 0., 0., -1., 0.)
    require(rollback.count(marker) == 1, "Expected the original rollback cutting plane")
    rollback = rollback.replace(marker, b"\x2b" + pack(">6d", new, 0., 0., 0., -1., 0.))
    return frame(graph.encode(xt)) + frame(rollback)
