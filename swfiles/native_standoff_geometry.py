# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change the length of the single blind Pad that forms a native hexagonal standoff."""
from collections import Counter
from math import dist, hypot, isclose, isfinite, sqrt
from struct import pack

from .native_body_position import codecs, require
from .native_blind_pad_trims import move_edge_trims
from .native_corner_pocket_journal import Journal
from .native_cylinder_2022_parasolid import split_partition
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _trimmed_edges(graph, state, old, new, side):
    for trim in (n for n in state.values() if n.type == 133):
        curve = state[trim["basis_curve"]]
        require(trim["parm_1"] == 0., "Unexpected finite standoff parameter")
        if curve.type == 30:
            length = old if abs(curve["direction"][1]) > .99 else side
            require(abs(trim["parm_2"] - length) < 1e-12, "Unmatched native standoff edge length")
    move_edge_trims(graph,state,axis=1,before=old,after=new)


def _history(data, graph):
    # SOLIDWORKS 2016 can retain a high-water identifier from a discarded edit.
    # Parse the verified three live links while leaving the source bytes on disk intact.
    journal = Journal.__new__(Journal)
    journal.reader = r = xt._Reader(data, True)
    xt._header(r)
    require(journal.u16() == 3 and r.byte() == 255, "Unknown standoff rollback header")
    partition, active = r.ptr(), r.ptr()
    counter_at = r.p
    highest = journal.u32()
    require(journal.u16() == 4 and r.byte() == 255, "Missing native standoff active mark")
    mark = journal.mark()
    require(active == partition+1 == mark.index, "Different standoff rollback owner")
    if highest != mark.identifier:
        require((highest, mark.identifier) == (28, 18), "Unrecognized standoff rollback generation")
        data = data[:counter_at] + pack(">I", mark.identifier) + data[counter_at+4:]
    return Journal(data, graph.schema_name, graph, expected_marks=3)


def rewrite_length(partition, sketch, old_mm, new_mm):
    """Retain the native hexagon, bore, face/edge IDs and exact historical rollback."""
    old, new = old_mm/1000, new_mm/1000
    require(all(isfinite(length) and 0 < length <= 1 for length in (old, new)), "Invalid standoff Pad length")
    segments = sketch["segments"]
    require(len(segments) == 8 and all(e["kind"] == "line" and not e["construction"] for e in segments[:6])
            and all(e["kind"] == "arc" and e["full_circle"] and e["center"] == [0.,0.,0.] for e in segments[6:])
            and [e["construction"] for e in segments[6:]] == [False, True], "Expected the original bored hexagon")
    corners = [(p["start"][0]/1000, -p["start"][1]/1000) for p in segments[:6]]
    inner = segments[6]["radius"]/1000
    apothem = segments[7]["radius"]/1000
    require(0 < inner < apothem and all(
            abs(hypot(*p) - 2*apothem/sqrt(3)) < 1e-12
            and abs(dist(p, corners[(i+1)%6]) - 2*apothem/sqrt(3)) < 1e-12
            and dist(segments[i]["end"], segments[(i+1)%6]["start"]) < 1e-8
            for i,p in enumerate(corners)), "The hexagonal bore profile has changed")
    primary, tail = split_partition(partition)
    delta, remainder = split_partition(tail)
    graph = codecs()[1]["decode"](xt, primary)
    require(not remainder and graph.schema_name in ("SCH_2800209_28002_13006", "SCH_3501256_35102_13006")
            and graph.encode(xt) == primary, "Unknown standoff Parasolid schema")
    marks = list(_history(delta, graph).replay())
    counts = [Counter(n.type for n in m.values()) for m in marks]
    require([(c[12],c[14],c[16]) for c in counts] == [(1,9,20),(0,0,0),(0,0,0)]
            and [counts[0][t] for t in (29,30,31,50,51)] == [12,18,2,8,1],
            "Unexpected standoff body, active faces or rollback state")
    require(not set(counts[0]) - {12,13,14,15,16,17,18,19,29,30,31,50,51,70,74,79,80,81,82,83,98,101,133,141},
            "Unknown cached standoff geometry")
    _trimmed_edges(graph, marks[0], old, new, 2*apothem/sqrt(3))
    seen = set()
    moved = Counter()
    for node in graph.nodes.values():
        k = node.kind
        if k not in (29,30,31,50,51):
            continue
        name = "centre" if k == 31 else "pvec"
        x,y,z = graph.value(node, name)
        require(y in (0., old), "A standoff plane or curve is away from its original endpoint")
        if (x,z) == (0.,0.):
            require(k in (31,50,51), "Unexpected central point")
            if k in (31,51):
                require(isclose(graph.value(node,"radius"), inner, rel_tol=0, abs_tol=1e-14),
                        "The stock and original through-bore disagree")
        else:
            matches = [i for i,p in enumerate(corners) if dist(p,(x,z)) < 1e-12]
            require(k in (29,30,50) and len(matches) == 1, "Unexpected outer-wall point")
            if k == 29:
                seen.add((matches[0], y))
        if y == old:
            moved[k] += 1
            graph.set_value(node, name, [x,new,z])
    require(len(seen) == 12 and moved == {29:6,30:12,31:1,50:7,51:1},
            "Unexpected native cap or lower/top seam grouping")
    return frame(graph.encode(xt)) + tail if old != new else partition
