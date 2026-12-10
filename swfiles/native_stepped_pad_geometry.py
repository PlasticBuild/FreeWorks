# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the two coaxial blind Pads and all four rollback states of the measured battery part."""
from collections import Counter
from hashlib import sha256
from math import isfinite, tau
from struct import pack, unpack_from

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import codecs, split_partition
from .native_corner_pocket_journal import IMAGE_TYPES, Journal
from .native_full_revolve_topology import attributes, reference
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_SCHEMAS = {"SCH_2800209_28002_13006", "SCH_3501256_35102_13006"}
# Historical 2016 graph and its first unedited conversion to 2024 retain old
# encoding and a non-current rollback high-water mark. Both allow all four sizes.
_SIGNATURES = {
    "c39c973454d9783dacb4f073b90782ea859641e2129257e44c5e7019e8efe180",
    "866baed513a420f076500a45338e0a33be0cc3d69adaa63dfb9d287e806600c4",
}
# The two retained untrimmed feature revisions and the two native rollback key
# orderings with finite rim caches. Each is independent of absolute save counters.
_REBUILT_FAMILIES = {"6e4dbda8665e7f28e83ffd69de224a2c14160aff6cc697c8641b03846e4fb557",
                     "e7c76a9a6cd9599ea654ceaa89a8536cac8d23dac216919bdd23a78fd9f9d172",
                     "1cc92554c99df8ca9d2bd4bc991efb11c4b9c00457428881e09004bc62cb195a",
                     "b3714e18af5c5bfd998fa5c68144e24d94504dd03174d97292c8b98107808c1a"}
_STOCK = {(31, 5), (31, 23), (50, 2), (50, 22), (51, 28)}
_HISTORY = {(31, 5), (31, 23), (50, 2)}
_GEOM = {29, 30, 31, 50, 51}


def _dimensions(mm):
    require(len(mm) == 4 and all(isinstance(v, (int, float)) and isfinite(v) and v > 0 for v in mm)
            and mm[0] > mm[2], "Use two positive blind lengths and a smaller coaxial upper diameter")
    return mm[0]/2000, mm[1]/1000, mm[2]/2000, mm[3]/1000


class _History(Journal):
    image_types = IMAGE_TYPES | {31, 51}

    def __init__(self, raw, graph):
        self.geometry_offsets = {}
        self.identifier_offsets = {}
        self.integer_arrays = {}
        self.cylinder_axes = {}
        self.reader = reader = xt._Reader(raw, True)
        xt._header(reader)
        require(self.u16() == 3 and reader.byte() == 255, "Missing stepped Pad rollback partition")
        partition, current = reader.ptr(), reader.ptr()
        high_offset = reader.p
        self.highest_offset = high_offset
        highest = self.u32()
        require(self.u16() == 4 and reader.byte() == 255, "Missing stepped Pad rollback mark")
        mark = self.mark()
        require(current == partition + 1 == mark.index, "Invalid stepped Pad rollback links")
        # The source and its first unchanged 2024 Save3 retain a high-water mark
        # from a discarded branch. Journal follows only the four live marks.
        if highest != mark.identifier:
            require((highest, mark.identifier) == (14, 9),
                    "Unexpected high-water mark in the stepped Pad rollback")
            raw = raw[:high_offset] + pack(">I", mark.identifier) + raw[high_offset+4:]
        super().__init__(raw, graph.schema_name, graph, expected_marks=4)

    def mark(self):
        mark = super().mark()
        self.identifier_offsets[mark.index] = self.reader.p - 4
        return mark

    def image(self):
        node = super().image()
        if node.type in _GEOM or node.type == 82:
            fields = self.image_bytes[node]
            offset = self.reader.p - sum(len(data) for _, data in fields)
            for name, data in fields:
                if name in ("pvec", "centre", "radius"):
                    self.geometry_offsets[node, name] = offset, len(data)
                elif node.type == 82 and name == "values":
                    self.integer_arrays[node] = offset
                elif node.type == 51 and name == "axis":
                    self.cylinder_axes[node] = offset
                offset += len(data)
        return node


def _roles(state):
    geometry = {(n.type, n["node_id"]): n for n in state.values() if n.type in _GEOM}
    require(len(geometry) == sum(n.type in _GEOM for n in state.values()), "Duplicate geometric owner")
    return geometry


def _trim_bases(state):
    """Bind each finite closed rim to its edge-owned circle and shared geometry link."""
    trims = [n for n in state.values() if n.type == 133]
    links = {n.index: n for n in state.values() if n.type == 141}
    if not trims:
        require(not links, "A stepped rim has an orphaned shared geometry link")
        return {}
    body, = (n for n in state.values() if n.type == 12)
    expected = {127: 5, 128: 23, 129: 87, 130: 86}
    require(len(trims) == len(links) == len(expected), "Expected four finite stepped rim trims")
    bases = {}
    for trim in trims:
        circle = state.get(trim["basis_curve"])
        require(circle is not None and circle.type == 31 and
                expected.get(trim["node_id"]) == circle["node_id"], "Wrong finite stepped rim basis")
        link = links.pop(circle["geometric_owner"], None)
        require(link is not None and link["owner"] == trim.index and link["shared_geometry"] == circle.index and
                link["next"] == link["previous"] == link.index and trim["owner"] == body.index,
                "Wrong finite stepped rim owner")
        require(trim["sense"] == "+" and trim["parm_1"] == 0. and trim["parm_2"] == tau and
                circle["x_axis"] == [1.,0.,0.], "Unexpected finite stepped rim interval")
        seam = [circle["radius"], 0., circle["centre"][2]]
        require(all(abs(a-b) < 1e-14 for field in ("point_1","point_2")
                    for a,b in zip(trim[field], seam, strict=True)), "Stale finite stepped rim endpoint")
        bases[trim.index] = (31, circle["node_id"])
    require(set(bases.values()) == {(31, curve) for curve in expected.values()} and not links,
            "Duplicate finite stepped rim")
    return bases


def _values(key, upper, dimensions):
    r, h, r2, h2 = dimensions
    lookup = {(31, 23): (0., r), (31, 5): (h, r), (50, 2): (h, None),
              (50, 22): (0., None), (51, 28): (h, r),
              (51, upper): (h+h2, r2), (50, upper+2): (h+h2, None),
              (31, upper+3): (h, r2), (31, upper+4): (h+h2, r2)}
    height, radius = lookup[key]
    fields = {"centre" if key[0] == 31 else "pvec": height}
    if radius is not None:
        fields["radius"] = radius
    return fields


def _read(partition, before_mm):
    dimensions = _dimensions(before_mm)
    primary, tail = split_partition(partition)
    raw, end = split_partition(tail)
    require(not end, "The stepped Pad must have two native geometry frames")
    graph = codecs()[1]["decode"](xt, primary)
    require(graph.schema_name in _SCHEMAS and graph.encode(xt) == primary, "Unexpected stepped Pad geometry encoding")
    history = _History(raw, graph)
    active, stock, empty, original = history.replay()
    history.trim_bases = _trim_bases(active)
    require(not any(_trim_bases(state) for state in (stock, empty, original)),
            "Unexpected historical finite stepped rim")
    geometry = _roles(active)
    upper, = (n for typ,n in geometry if typ == 51 and n != 28)
    require(upper in (78, 83), "Unrecognized upper cylinder identity")
    expected = _STOCK | {(51, upper), (50, upper+2), (31, upper+3), (31, upper+4)}
    require(set(geometry) == expected and set(_roles(stock)) == _STOCK, "Unrecognized stepped material history")
    for state, counts in zip((active, stock, empty, original), ((1,5,4),(1,3,2),(0,0,0),(0,0,0)),strict=True):
        require(tuple(sum(n.type==t for n in state.values()) for t in (12,14,16)) == counts,
                "A stepped Pad rollback has different faces, edges or bodies")
        for key,n in _roles(state).items():
            owner = state[n["owner"]]
            require(owner.type == (16 if key[0] == 31 else 14)
                    and owner["curve" if key[0] == 31 else "surface"] == n.index,
                    "A stepped Pad curve or surface has changed its owner")
            for name,want in _values(key,upper,dimensions).items():
                value = n[name]
                if name != "radius":
                    require(value[:2] == [0.,0.], "Stepped Pad axes are no longer coaxial with Z")
                    value=value[2]
                require(abs(value-want)<1e-14, "Stored stepped geometry disagrees with its four dimensions")
    producers = {}
    for i,node in graph.nodes.items():
        if node.kind == 14:
            surface = graph.nodes[reference(graph,i,"surface")]
            path = attributes(graph,i)["FACE_ID_2001"][0]
            producers[graph.value(surface,"node_id")] = (path[0],path[1],path[4])
    require(producers == {28:(74,32,1), 2:(40,32,1),22:(40,32,0),
                          upper:(83,42,2),upper+2:(81,42,1)}, "A stepped surface lost its native Pad owner")
    before_images = _STOCK if history.trim_bases else _HISTORY
    require(Counter((n.type,n["node_id"]) for n in history.image_bytes if n.type in _GEOM)
            == Counter(before_images), "Unexpected saved rollback geometry")
    return graph, raw, history, geometry, upper


def _encode(graph, raw, history, geometry, upper, before, after, *, normalize=False):
    data = bytearray(raw)
    for key,n in geometry.items():
        node = graph.nodes[n.index]
        was = _values(key,upper,before)
        for field,value in _values(key,upper,after).items():
            if normalize or was[field] != value:
                if field != "radius":
                    value = [*graph.value(node,field)[:2],value]
                graph.set_value(node,field,value)
    for index, key in history.trim_bases.items():
        old = _values(key, upper, before)
        new = _values(key, upper, after)
        if normalize or old != new:
            trim = graph.nodes[index]
            for field in ("point_1", "point_2"):
                seam = list(graph.value(trim, field))
                if normalize or old["radius"] != new["radius"]:
                    seam[0] = new["radius"]
                if normalize or old["centre"] != new["centre"]:
                    seam[2] = new["centre"]
                graph.set_value(trim, field, seam)
    for (node,field),(off,size) in history.geometry_offsets.items():
        key = node.type,node["node_id"]
        was = _values(key,upper,before)[field]
        value = _values(key,upper,after)[field]
        require((field == "radius" and size == 8) or (field in ("pvec","centre") and size == 24),
                "Unexpected stepped rollback geometry field")
        offset = off + size - 8
        require(abs(unpack_from(">d",raw,offset)[0]-was)<1e-14, "Stale saved historical Pad geometry")
        if normalize or was != value:
            data[offset:offset+8] = pack(">d", value)
    return graph.encode(xt), bytes(data)


def _signature(decoded, dimensions, *, qualify=False):
    main, delta = _encode(*decoded, dimensions, (0.,0.,0.,0.), normalize=True)
    digest = sha256(main+delta).hexdigest()
    if qualify and digest not in _SIGNATURES:
        from .native_stepped_pad_lineage import signature
        require(decoded[-1] == 83, "Unmeasured stepped Pad trim or rollback lineage")
        graph = codecs()[1]["decode"](xt, main)
        try:
            family = signature(graph, _History(delta, graph), delta)
        except (KeyError, TypeError, IndexError) as exc:
            raise ValueError("Incomplete stepped Pad rollback attributes") from exc
        require(family in _REBUILT_FAMILIES, "Unmeasured stepped Pad trim or rollback lineage")
    return digest


def rewrite_partition(partition, before_mm, after_mm):
    """Rewrite lower diameter, lower height, upper diameter and upper height (millimetres)."""
    before, after = _dimensions(before_mm), _dimensions(after_mm)
    decoded = _read(partition,before_mm)
    signature = _signature(decoded,before,qualify=True)
    if before == after:
        return partition
    decoded = _read(partition,before_mm)
    main,delta = _encode(*decoded,before,after)
    result = frame(main)+frame(delta)
    require(_signature(_read(result,after_mm),after) == signature, "A stepped Pad rewrite changed an unowned field")
    return result
