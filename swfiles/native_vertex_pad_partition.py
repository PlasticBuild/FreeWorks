# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve both solids and earlier Pad shapes for the measured up-to-vertex parts."""
from collections import Counter
from hashlib import sha256
from itertools import product
from math import isclose, isfinite
from struct import pack_into

from swfiles.native_body_position import codecs, require
from swfiles.native_corner_pocket_journal import Journal
from swfiles.native_cylinder_2022_parasolid import split_partition
from swfiles.native_patterned_cut_radius_rollback import frame
from swfiles.sw2fc import xt


OLD = "SCH_3201255_32001_13006"
NEW = "SCH_3501256_35102_13006"
LAYOUTS = {
    (OLD, True): ("a8498633c8a2e36768da2991c61360a2692376a7524888020ae4b2b9b2c54514",
                  "c3f2aea119f56838d6d5a65c1efc0a433c21d845ffcb4d75ff76fe64c55348ad"),
    (OLD, False): ("01b05149b2878f3543e70075c4041cc79bdad76234aa0d070e1bed797e9ae901",
                   "d14153591b0deeb8f49a80e4f0210436c5bce3d29b95ba9930efb623292b2654"),
    (NEW, True): ("27315f875b0161117900ab4c4e7ef931a63f03f5787556329919eaf02c0fd314",
                  "32884a1e7030c4000b9ee73646d2fcbb14458d0ca04ac611e8a3c53e831bcc8a"),
    (NEW, False): ("f609e646dd8024521fdf09273aa81b8a89567843bd67f3d77d12093f448e511a",
                   "16b78b892918f8ad562c66bd27dc3381730f12eccb340ea8a7159b6e818ebac8"),
}


def at(a,b):
    return isclose(a, b, rel_tol=0, abs_tol=1.e-14)


def point_sets(state):
    bodies = {}
    for n in state.values():
        if n.type == 18:
            owner = n["owner"]
            bodies.setdefault(owner, set()).add(tuple(state[n["point"]]["pvec"]))
    require(set(bodies) == {i for i, n in state.items() if n.type == 12}, "Up-to-vertex body has no vertices")
    return list(bodies.values())


def geometry_states(main, delta, low, selected, other):
    """Bind both ends to their live bodies and the exact upstream rollback states."""
    codec = codecs()[1]
    graph = codec["decode"](xt, main)
    require(graph.schema_name in (OLD,NEW) and graph.encode(xt) == main, "Unknown native up-to-vertex partition")
    low_z, high_z = (selected, other) if low else (other, selected)
    require(1.e-8 < low_z < high_z - 1.e-8, "Up-to-vertex cap order changed")
    journal = Journal(delta, graph.schema_name, graph, expected_marks=5)
    active, merged, first, empty, initial = journal.replay()
    def normalized(row):
        x,y,z = row
        levels = [v for v in (0.,low_z,high_z) if at(z,v)]
        require(len(levels) == 1, "Unknown vertex height in saved Pad states")
        return x,y,levels[0]
    def match(state, required):
        actual = [frozenset(normalized(v) for v in points) for points in point_sets(state)]
        require(Counter(actual) == Counter(map(frozenset, required)), "Up-to-vertex saved bodies do not agree")
    original = set(product((0.,.01),(0.,.02),(0.,low_z)))
    stepped = set(product((0.,.01),(0.,.02),(0.,))) | set(product((0.,.01),(0.,.01),(low_z,)))
    stepped |= set(product((0.,.01),(.01,.02),(high_z,)))
    final = set(product((.012,.02),(0.,.008),(0.,selected)))
    match(active,[stepped, final])
    match(merged,[stepped])
    match(first,[original])
    match(empty,[])
    match(initial,[])
    return graph, journal


def rewrite_levels(graph, journal, delta, *, low, before, after):
    counts = Counter()
    for n in graph.nodes.values():
        if n.kind not in (29,30,50):
            continue
        x, y, z = graph.value(n,"pvec")
        if at(z,before):
            graph.set_value(n,"pvec",[x,y,after])
            counts[n.kind] += 1
    expected = {29:8,30:16 if low else 14,50:10 if low else 7}
    require(counts == expected, "Unknown terminal face, curve or point layout")
    changes = Counter()
    patched = bytearray(delta)
    for node, offset in journal.position_offsets.items():
        if at(node["pvec"][2],before):
            changes[node.type] += 1
            pack_into(">d", patched, offset+16,after)
    require(changes == ({29:4,30:4,50:1} if low else {}), "Unknown earlier Pad coordinate layout")
    return graph.encode(xt), bytes(patched)


def rewrite_partition(data, *, low, before, after, other):
    require(all(isfinite(v) for v in (before,after,other)) and (1.e-8 < after < other - 1.e-8 if low
            else 1.e-8 < other < after - 1.e-8), "Edited Pad would cross the selected vertex")
    main, packed_delta = split_partition(data)
    delta, extra = split_partition(packed_delta)
    require(not extra, "Unknown trailing up-to-vertex partition")
    graph, journal = geometry_states(main, delta, low, before, other)
    reference = .01 if low else .022
    canonical_main, canonical_delta = rewrite_levels(graph, journal, delta, low=low, before=before, after=reference)
    key = graph.schema_name, low
    actual = sha256(canonical_main).hexdigest(), sha256(canonical_delta).hexdigest()
    if actual != LAYOUTS[key]:
        require(graph.schema_name == NEW, "Unknown source native bodies or earlier up-to-vertex history")
        from .native_vertex_pad_revision import verify

        verify(graph, canonical_delta, low)
    if after == before:
        return data
    # The typed journal records still contain the original values. Use the original
    # graph here too, so a repeat edit has the same treatment as a native source.
    graph = codecs()[1]["decode"](xt,main)
    result, rollback = rewrite_levels(graph,journal,delta,low=low,before=before,after=after)
    geometry_states(result,rollback,low,after,other)
    return frame(result) + (packed_delta if rollback == delta else frame(rollback))

