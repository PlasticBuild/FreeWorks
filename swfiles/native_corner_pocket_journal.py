# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and replay the backward stock journals used by the rectangular Pocket writer."""
from dataclasses import dataclass
from collections import Counter
from hashlib import sha256
from itertools import product
from struct import pack, unpack_from

from .sw2fc import xt
from .native_cylinder_2022_parasolid import split_partition


def require(condition, message):
    if not condition:
        raise ValueError("Unsupported rectangular Pocket rollback: " + message)


END = b"\0\1\0\1"
IMAGE_TYPES = {12, 13, 14, 15, 16, 17, 18, 19, 29, 30, 50, 70, 74, 81, 82, 98, 101}


@dataclass(frozen=True)
class Mark:
    index: int
    previous: int
    following: int
    counts: tuple
    key: int
    identifier: int


@dataclass
class Change:
    restored: dict
    removed: dict
    older: dict


class Journal:
    image_types = IMAGE_TYPES

    def __init__(self, data, schema, primary, *, expected_marks=4, max_bytes=32768):
        require(256 <= len(data) <= max_bytes, "stream size")
        self.reader = r = xt._Reader(data, True)
        header = xt._header(r)
        require(header["schema"] == schema == primary.schema_name and header["max_types"] == primary.max_types and
                header["description"] == ": TRANSMIT FILE (deltas) created by modeller version " + schema.split("_")[1],
                "delta header")
        self.schemas = {}
        self.primary = primary
        self.image_bytes = {}
        self.position_offsets = {}
        self.map_ends = []
        require(self.u16() == 3 and r.byte() == 255, "partition definition")
        partition, current = r.ptr(), r.ptr()
        highest = self.u32()
        require(self.u16() == 4 and r.byte() == 255, "first mark definition")
        mark = self.mark()
        require(partition > 0 and partition + 1 == current == mark.index and self.valid_highest(highest, mark),
                "partition mark")
        self.marks = {}
        self.changes = {}
        self.current = current
        leading = self.images()
        removed = self.index_map()
        self.add(mark, Change(leading, removed, self.images()))
        while r.p < len(data):
            if self.at_end():
                self.finish()
                break
            marks = []
            while data[r.p:r.p + 2] == b"\0\4":
                r.p += 2
                marks.append(self.mark())
            require(bool(marks), "missing older mark")
            restored = self.images()
            for entry in marks[:-1]:
                self.add(entry, Change({}, {}, {}))
            if r.p == len(data):
                self.add(marks[-1], Change(restored, {}, {}))
                break
            removed = self.index_map()
            self.add(marks[-1], Change(restored, removed, self.images()))
        require(r.p == len(data) and len(self.marks) == expected_marks, "incomplete journal main line")

    def u16(self):
        self.reader.need(2)
        value, = unpack_from(">H", self.reader.b, self.reader.p)
        self.reader.p += 2
        return value

    def valid_highest(self, highest, mark):
        return highest == mark.identifier

    def u32(self):
        self.reader.need(4)
        value, = unpack_from(">I", self.reader.b, self.reader.p)
        self.reader.p += 4
        return value

    def mark(self):
        idx, prev, follow, right, left = (self.reader.ptr() for _ in range(5))
        counts = tuple(self.u32() for _ in range(3))
        key = self.u32()
        require(self.reader.byte() == 0 and not right and not left, "branched or forward mark")
        return Mark(idx, prev, follow, counts, key, self.u32())

    def add(self, mark, change):
        require(mark.index > 0 and mark.index not in self.marks, "duplicate mark")
        self.marks[mark.index] = mark
        self.changes[mark.index] = change

    def at_end(self):
        r = self.reader
        return r.b[r.p:r.p + 4] == END

    def finish(self):
        require(self.at_end(), "invalid section end")
        self.reader.p += 4

    def images(self):
        nodes = {}
        while not self.at_end():
            node = self.image()
            require(node.index not in nodes, "duplicate image")
            nodes[node.index] = node
        self.finish()
        return nodes

    def index_map(self):
        removed = {}
        while True:
            index = self.reader.ptr()
            if not index:
                break
            kind = self.u16()
            require(index not in removed and kind in self.primary.schemas, "invalid mapped index or type")
            removed[index] = kind
        self.map_ends.append(self.u32())
        return removed

    def image(self):
        r = self.reader
        kind = self.u16()
        require(kind in self.image_types, "unknown image type")
        if kind not in self.schemas:
            fields = tuple(xt._read_schema(r, kind, True))
            if kind in self.primary.schemas:
                require(fields == self.primary.schemas[kind].fields, "incompatible node definition")
            self.schemas[kind] = fields
        fields = self.schemas[kind]
        length = None
        if any(n == "*" for _, _, n, _ in fields):
            length = self.u32()
            require(length <= 4096, "oversized variable array")
        index = r.ptr()
        require(index > 0, "null image")
        values = {}
        encoded = []
        position = None
        for name, fmt, count, transmitted in fields:
            if count == "*" and not transmitted:
                values[name] = None
                continue
            n = length if count == "*" else count
            start = r.p
            if fmt == "c" and count == "*":
                value = r.string(n)
            else:
                cells = []
                for _ in range(n):
                    if fmt == "p":
                        val = r.ptr()
                        flag = r.byte()
                        require(flag < 2, "pointer status")
                    else:
                        require(fmt != "h", "unsupported homogeneous vector")
                        val = r.value(fmt)
                    cells.append(val)
                value = cells[0] if count == 1 else cells
            values[name] = value
            encoded.append((name, r.b[start:r.p]))
            if name == "pvec" and fmt == "v" and count == 1:
                position = start
        node = xt.Node(kind, index, values)
        self.image_bytes[node] = encoded
        if position is not None:
            self.position_offsets[node] = position
        return node

    def replay(self):
        graph = self.primary
        def convert(value):
            if isinstance(value, list):
                return [convert(cell) for cell in value]
            return getattr(value, "target", value)

        state = {idx: xt.Node(node.kind, idx, {spec[0]: convert(value) for spec, value
                  in zip(graph.schemas[node.kind].fields, node.values, strict=True)}) for idx, node in graph.nodes.items()}
        idx, successor, visited = self.current, 0, set()
        while idx:
            require(idx in self.marks and idx not in visited, "missing or cyclic mark")
            visited.add(idx)
            mark = self.marks[idx]
            require(mark.following == successor, "broken forward link")
            for node in state.values():
                fields = self.schemas[node.type] if node.type in self.schemas else graph.schemas[node.type].fields
                for name, fmt, count, transmitted in fields:
                    if fmt != "p" or not transmitted:
                        continue
                    cell = node.f[name]
                    pointers = (cell,) if count == 1 else cell
                    require(all(n == 0 or n in state for n in pointers), "dangling pointer")
            yield state.copy()
            change = self.changes[idx]
            for target, kind in change.removed.items():
                require(target in state and state[target].type == kind, "removed node has the wrong type or source")
            for target in change.restored:
                require(target not in state, "restored index exists in source")
            for target, node in change.older.items():
                require(target in state and state[target].type == node.type and target not in change.removed,
                        "previous image has the wrong type or source")
            if not mark.previous:
                require(not change.restored and not change.older and not change.removed, "nonempty initial mark")
            for target in change.removed:
                del state[target]
            state.update(change.restored)
            state.update(change.older)
            successor, idx = idx, mark.previous
        require(visited == self.marks.keys(), "off-line mark")

def stock_box(state, cap, active=None):
    """Verify the six bounded planes, 12 shared straight edges and eight box corners."""
    limits = (-cap, cap) if isinstance(cap, (float, int)) else tuple(cap)
    require(len(limits) == 2 and limits[0] < 0 < limits[1], "invalid signed stock limits")
    groups = {}
    for node in state.values():
        groups.setdefault(node.type, []).append(node)
    expected = {12: 1, 14: 6, 15: 6, 16: 12, 17: 24, 18: 8, 19: 2, 29: 8, 30: 12, 50: 6}
    require(all(len(groups.get(kind, ())) == n for kind, n in expected.items()), "stock topology counts")
    def coordinate(v):
        # SOLIDWORKS sketch solving can leave a perpendicular line a few
        # floating-point ulps off-axis. Only use this rounding for geometric
        # tests; the layout digest still sees every original coordinate byte.
        return v if active is None else round(v, 14)

    def position(row):
        return tuple(coordinate(v) for v in row)

    stock_points = {tuple(n["pvec"]) for n in groups[29]}
    if active is None:
        width = height = .04
    else:
        caps = {tuple(n["pvec"]) for n in active.values()
                if n.type == 29 and n["pvec"][2] in limits}
        require(len(caps) == 8 and caps == stock_points, "stock ends disagree with the current part")
        width = max(coordinate(p[0]) for p in caps)
        height = max(coordinate(p[1]) for p in caps)
        require(width > 0 and height > 0, "empty stock bounds")
    corners = set(product((0.0, width), (0.0, height), map(coordinate, limits)))
    require({position(p) for p in stock_points} == corners, "stock bounds")
    body, = groups[12]
    for vertex in groups[18]:
        require(vertex["owner"] == body.index and state[vertex["point"]]["owner"] == vertex.index, "stock vertex")
    planes = set()
    fins = set()
    used_edges = Counter()
    for face in groups[14]:
        loop, surface = state[face["loop"]], state[face["surface"]]
        require(loop["face"] == face.index and not loop["next"] and surface["owner"] == face.index, "stock face")
        normal = position(surface["normal"])
        axes = [i for i, val in enumerate(normal) if abs(val) == 1]
        require(len(axes) == 1 and sum(abs(v) for v in normal) == 1, "non-axial stock plane")
        axis, = axes
        plane = coordinate(surface["pvec"][axis])
        planes.add((axis, plane))
        start = current = loop["fin"]
        boundary = set()
        for _ in range(4):
            fin = state[current]
            require(current not in fins and fin["loop"] == loop.index and
                    state[fin["forward"]]["backward"] == current, "broken rectangular loop")
            fins.add(current)
            other = state[fin["other"]]
            edge = state[fin["edge"]]
            require(other["other"] == current and other["edge"] == edge.index and edge["owner"] == body.index,
                    "unpaired stock edge")
            p = position(state[state[fin["vertex"]]["point"]]["pvec"])
            end = position(state[state[other["vertex"]]["point"]]["pvec"])
            vector = tuple(b-a for a, b in zip(p, end))
            changes = [i for i, v in enumerate(vector) if v]
            require(p in corners and end in corners and p[axis] == end[axis] == plane
                    and len(changes) == 1, "edge off stock face")
            along, = changes
            curve = state[edge["curve"]]
            require(curve.type == 30 and curve["owner"] == edge.index and abs(coordinate(curve["direction"][along])) == 1
                    and all(coordinate(curve["direction"][i]) == 0 and coordinate(curve["pvec"][i]) == p[i]
                            for i in range(3) if i != along), "stock edge line")
            used_edges[edge.index] += 1
            boundary.add(p)
            current = fin["forward"]
        require(current == start and boundary == {c for c in corners if c[axis] == plane},
                "stock face does not cover the measured rectangle")
    require(len(planes) == 6 and len(used_edges) == 12 and set(used_edges.values()) == {2}, "open stock shell")


def bound_fields(active, stock, *, fresh=False, extra_body_matches=()):
    """Identify varying native integer arrays by owning persistent attribute and bind their values."""
    def attributes(state):
        nodes = [n for n in state.values() if n.type == 81]
        by_id = {n["node_id"]: n for n in nodes}
        require(len(by_id) == len(nodes), "duplicate attribute ID")
        return by_id

    old, new = attributes(stock), attributes(active)
    changing = set()

    def field(state, attrs, attr_id, slot):
        n = state[attrs[attr_id]["fields"][slot]]
        require(n.type == 82 and n.f.keys() == {"values"}, "integer-attribute schema")
        if state is stock:
            changing.add(n.index)
        return n["values"]

    # All six stock faces share the same six-integer record. Four untouched
    # faces preserve the source's complete record through the cut.
    stamp = field(active, new, 210, 0)
    require(len(stamp) == 6 and stamp[0] == 0 and stamp[3:] == [0, 0, 0], "stock face stamp")
    sequence, zero = field(active, new, 219, 3)
    require(zero == 0, "stock face sequence")
    for offset, attr_id in enumerate((217, 219, 209, 211, 213, 215), -1):
        expected = [sequence + offset, 0]
        require(field(stock, old, attr_id, 3) == expected and field(stock, old, attr_id-1, 0) == stamp,
                "source face history")
        if attr_id in (211, 213, 217, 219):
            require(field(active, new, attr_id, 3) == expected and field(active, new, attr_id-1, 0) == stamp,
                    "source face history mismatch")

    (old_count,) = field(stock, old, 200, 1)
    require(field(active, new, 200, 1) == [old_count + 2], "source body counter")
    if fresh:
        # The cut replaces two stock side faces. Their earlier images keep
        # the same generating Pad identity and face number as their surviving
        # counterparts, even in independent trees with a different stamp.
        tag, pad, stamp, zero, end, suffix = field(active, new, 217, 2)
        require(tag == 40 and pad > 0 and zero == end == suffix == 0, "stock Pad identity")
        for old_id, active_id, tag, side in (
            (217, 217, 40, 0), (219, 219, 40, 1),
            (215, 250, 74, 1), (213, 213, 74, 2), (211, 211, 74, 3), (209, 264, 74, 4),
        ):
            expected = [tag, pad, stamp, 0, side] + ([0] if tag == 40 else [])
            require(field(stock, old, old_id, 2) == expected and field(active, new, active_id, 2) == expected,
                    "stock face does not belong to the current Pad")
    (base,) = field(stock, old, 231, 0)
    (active_face,) = field(active, new, 226, 0)
    low = active_face & 65535
    for attr_id, difference in enumerate((108, 102, 104, 106, 2, 239), 225):
        expected = (((base + difference) & 65535) << 16) | low
        (actual,) = field(stock, old, attr_id, 0)
        require(actual & 0xffffffff == expected, "stock face identity word")
        if attr_id in (226, 227, 229, 230):
            require(field(active, new, attr_id, 0) == [actual], "active face identity word")
    require(0 <= base <= 65535 or base in extra_body_matches, "stock body identity word")
    return changing


def stock_signature(journal, stock_cap, *, fresh=False):
    active, stock, earlier, initial = journal.replay()
    stock_box(stock, stock_cap, active if fresh else None)
    for state in (earlier, initial):
        require(Counter(n.type for n in state.values()).keys() == {79, 80, 101}, "nonempty earlier geometry")
        assembly, = (n for n in state.values() if n.type == 101)
        require(not assembly["body"], "body before stock")
    changing = bound_fields(active, stock, fresh=fresh)
    # stock_box compared these exact corners with the active end caps. A
    # resized stock may move them, while every prior geometry image must
    # still reference its original lower or upper corner on all three axes.
    position_roles = {}
    if fresh:
        corners = {tuple(n["pvec"]) for n in stock.values() if n.type == 29}
        halfway = [max(p[axis] for p in corners) / 2 for axis in (0, 1)]
        position_roles = {p: bytes((p[0] > halfway[0], p[1] > halfway[1], p[2] > 0)) for p in corners}
        require(len(set(position_roles.values())) == 8, "ambiguous rollback corner identities")
    # Compare every typed field, including pointer flags, with the measured
    # journal shapes. Only the source-bound integer arrays above vary.
    h = sha256()
    def item(blob):
        h.update(pack(">I", len(blob)))
        h.update(blob)
    idx = journal.current
    ordered = []
    while idx:
        stop = journal.marks[idx]
        ordered.append(stop)
        idx = stop.previous
    first, second, third, fourth = ordered
    keys = (first.key, second.key, third.key, fourth.key)
    valid_keys = {(1, 4, 5, 0), (1, 5, 4, 0)}
    if fresh:
        valid_keys = {(3, 1, 2, 0), (1, 5, 4, 0), (1, 3, 4, 0)}
        item(pack(">4I", *keys))
    require(first.identifier == second.identifier + 3 and second.identifier > third.identifier == 3
            and fourth.identifier == 1 and keys in valid_keys, "mark identifiers and direction")
    item(pack(">3I", *journal.map_ends))
    for mark in ordered:
        item(pack(">4I", mark.index, *mark.counts))
        change = journal.changes[mark.index]
        for idx, kind in sorted(change.removed.items()):
            item(pack(">II", idx, kind))
        item(b"end of index map")
        for images in (change.restored, change.older):
            for idx, n in sorted(images.items()):
                item(pack(">II", idx, n.type))
                for name, encoded in journal.image_bytes[n]:
                    item(name.encode("ascii"))
                    if fresh and name == "pvec":
                        p = tuple(n["pvec"])
                        require(stock.get(idx) is n and p in position_roles, "rollback position disagrees with its stock corner")
                        item(position_roles[p])
                    elif fresh and n.type == 50 and name == "normal" and n["normal"] == [0., -.9999999999999999, 0.]:
                        # A native rebuild of the resized sketch rounded the
                        # negative-Y surface normal by one ulp in both states.
                        require(stock.get(idx) is n and idx in active and active[idx].type == 50
                                and active[idx]["normal"] == n["normal"], "rollback normal differs from the active surface")
                        item(pack(">3d", 0., -1., 0.))
                    elif n.type == 82 and idx in changing:
                        item(pack(">I", len(encoded)))
                    else:
                        item(encoded)
            item(b"end of images")
    return h.hexdigest()

# A typed layout fingerprint includes the map entries, marks, node identities,
# pointer targets/status and all constant fields. The source-linked fresh-part
# layouts come from an independently authored part with four driving dimensions.
_FRESH_LAYOUTS = {
    5023: "51ab86102d39d5cee3308eb16f291f0d94a98ee07b7168d3d12f44870a4ce24b",
    # Native re-saves after editing a named corner sketch dimension. Both
    # replay through the stock and the two empty pre-stock marks.
    5417: "0bbf642b58f4d7842e32ed302dd7d7cacb6be069dd0157a60ce47797dc1fa6f1",
    5419: "dc36c2fb0781019cd5e43ff5bd87f24f7a16459f5861d582dd12825fe40c3c1c",
    5437: "d74695c84577a3ba59d6d087ccf9612db145bfca292c1f5f145fb4a90417304f",
    5439: "2a13a384e488eec7a108b0bf23888887fcdbe106c0e374d769869bc0e48f8d09",
    5459: "e46cd428156d52a5b53f5d9eb731af1f1489eefd0a906248c9ba5ef04c524f11",
    5479: "63fa5663777525080614212454ae34439cc3b3b6024b0de576e2d34eccc052c9",
    5503: "9ad963fd0353657bdfefb2f4c97d495df01445750f2b7cbeec6a4716de3273f4",
    5707: "3ccd5945524d08f89957d0ad8c0d0bb28a10f85130e55ef59b8714827e91d63c",
    6075: "d29d9d48cba26238c6f46b0fab4f9d89c39b19c16631a14c79015917abe03728",
}

# SOLIDWORKS rewrote the same four-mark stock/Pocket history with distinct
# native plane and line basis roundoff. Match complete observed signatures
# so changes to any other typed field still reject the journal.
_FRESH_SIGNATURE_ALTERNATIVES = {
    5023: ("a74e6134e2e18fd043a071ffeb0c7133dee62d7e45434342b708a0b534a20c2d",),
    6075: ("f231a8bca05a0d42006e9cc270222f858c03f6439c743548a388a63bedfaa8c8",
           "e0d4030f9bb0e385263efa23ccec9304b5a25aa8365f0acd808d4366e88599d4"),
}
LAYOUTS = {
    (False, False): {
        4872: "33328cb9abb92597d27cc5b649e7a761a0778a318e09ef824b2ecace922baa7d",
        4912: "664f0b7e5eb71238dcb85ad6adf97a31afac7f66e8ebfc1f29140befbf740865",
    },
    (True, False): {
        5435: "297c4e8a94c056e2703519478cdc4536b95625cb698f5b4c225f1e98eee3af57",
        5475: "88274c3e2791578029c70325b1d8b1cd5c4aef0ee54e8b517b3a296a884ee0fc",
    },
    (False, True): {
        **_FRESH_LAYOUTS,
        5435: "796e456693a4c2f45c73a9a3bd56d6f6b72e3fb779bbfa98438db1808949fbf4",
        5475: "f5d53f92f42fc04723ff28d4dc5d31e2dfac3f7686afb7e244e36dbe9d5854f7",
    },
}


def verify_source_journal(primary, raw, schema, stock_cap, reversed_cut, second_direction):
    from .native_body_position import codecs
    expected = LAYOUTS.get((reversed_cut, second_direction), {}).get(len(raw))
    require(expected is not None, "unknown journal direction or size")
    graph = codecs()[1]["decode"](xt, primary)
    try:
        journal = Journal(raw, schema, graph)
        actual = stock_signature(journal, stock_cap, fresh=len(raw) in _FRESH_LAYOUTS)
        # Saving and reopening the stock before sketching the cut gives the
        # stock rollback mark a different key. Every typed record still
        # has to match one of the native saves measured for this direction.
        accepted = {expected}
        if not reversed_cut and second_direction:
            accepted.update(_FRESH_SIGNATURE_ALTERNATIVES.get(len(raw), ()))
        require(actual in accepted, "unmeasured typed journal layout")
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("Unknown field or reference in rectangular Pocket rollback") from error


# These native deltas were fully decoded. Their geometry restores only the stock
# ends and side planes. Keys bind the primary modeller schema and cut directions.
_OLD = "SCH_3201255_32001_13006"
_NEW = "SCH_3501256_35102_13006"
_STOCK_JOURNALS = {
    (_OLD, False, False, 4092): "04ce640d1841ffe96dae69ac8aca4f7e2c6be19ab78771df2b152b818684c84f",
    (_OLD, True, False, 4522): "146637a7e258a326b93dcf32fdaa3fb4b8ed5f3b8272d89be0e4d1ec7c3224a0",
    (_OLD, False, True, 4522): "d4e172784df4809ab874035d048779cb0bb8e0f298cd3bea332cd7338258f7df",
    (_NEW, False, False, 4872): "6170a0973ea5997889d771eca1c565890f8c7d560ab4013f12b1b49b6ab7e9c7",
    (_NEW, True, False, 5435): "bd92d4457acf917614b283475ba6dcd89d7c12e0789932c1e05f9d46cb7f3682",
    (_NEW, False, True, 5435): "92eb272849c9f99e36b89842854ee40f38a4a47d8bf3c9a1ed3b5994b7ee2e4b",
    (_NEW, False, False, 4912): "a6caedefa785f6bb727d463088fdd9b76d98ed3c39ef57b84e146a6241071835",
    (_NEW, True, False, 5475): "7f2c488b0c04aae09b0e432ab80d6e8831bfb2ece5b97253c3342a016746a8a1",
    (_NEW, False, True, 5475): "f6af5d7c1352bc551dc70b494d6778a8643fcdf220c6198c34f2239f8bf740ff",
}


def require_stock_rollback(framed_journal, *, schema, stock_limits, reversed_cut, second_direction, primary=None):
    """Reject unsupported rollback data before preserving the original compressed frame."""
    stock_cap = .015 if second_direction else .01
    if len(framed_journal) < 36:
        raise ValueError("Unmeasured corner-pocket stock or missing rollback frame.")
    size, = unpack_from("<I", framed_journal, 20)
    if tuple(stock_limits) != (-stock_cap, stock_cap):
        require(schema == _NEW and primary is not None and second_direction and not reversed_cut
                and size in _FRESH_LAYOUTS, "unmeasured stock limits or journal")
        stock_cap = tuple(stock_limits)
    if schema == _NEW and primary is not None:
        if size not in LAYOUTS.get((reversed_cut, second_direction), {}):
            raise ValueError("Unknown corner-pocket rollback size or direction.")
        raw, trailing = split_partition(framed_journal)
        if trailing:
            raise ValueError("Unexpected data after the corner-pocket rollback.")
        verify_source_journal(primary, raw, schema, stock_cap, reversed_cut, second_direction)
        return
    digest = _STOCK_JOURNALS.get((schema, reversed_cut, second_direction, size))
    if digest is None:
        raise ValueError("Unmeasured corner-pocket journal generation, direction, or size.")
    raw, trailing = split_partition(framed_journal)
    if trailing or sha256(raw).hexdigest() != digest:
        raise ValueError("Unmeasured corner-pocket rollback data.")
