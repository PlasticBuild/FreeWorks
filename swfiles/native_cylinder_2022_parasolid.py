# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bounded typed reader/editor for the measured Parasolid 13006 cylinder."""

from dataclasses import dataclass
from struct import pack, unpack_from
from zlib import compress, decompressobj, error as ZlibError


ZLB_GUID = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")
SCHEMA = "SCH_3501256_35102_13006"
PRIMARY_SIZE = 3629
NODE_COUNT = 88
VECTOR_WIDTH = {"v": 3, "h": 3, "i": 2, "b": 6}


@dataclass(frozen=True)
class Reference:
    target: int
    long_quotient: int | None = None

    @classmethod
    def read(cls, reader):
        start = reader.p
        target = reader.ptr()
        quotient = unpack_from(">h", reader.b, start + 2)[0] if reader.p - start == 4 else None
        return cls(target, quotient)

    def encode(self):
        if self.long_quotient is None and 0 <= self.target < 32767:
            return pack(">h", self.target + 1)
        quotient = self.long_quotient if self.long_quotient is not None else self.target // 32767
        remainder = quotient * 32767 - self.target - 1
        if not 0 < quotient <= 32767 or not -32768 <= remainder < 0:
            raise ValueError(f"out-of-range Parasolid pointer {self}")
        return pack(">hh", remainder, quotient)


@dataclass(frozen=True)
class Schema:
    fields: tuple
    descriptor: bytes


@dataclass
class Node:
    kind: int
    identity: Reference
    length: int | None
    values: list


@dataclass
class Graph:
    description: str
    schema_name: str
    max_types: int
    schemas: dict
    nodes: dict
    footer: bytes

    def field(self, node, name):
        matches = [i for i, field in enumerate(self.schemas[node.kind].fields) if field[0] == name]
        if len(matches) != 1:
            raise ValueError(f"Field {name} is not unique in node {node.identity.target}")
        return matches[0]

    def value(self, node, name):
        return node.values[self.field(node, name)]

    def set_value(self, node, name, value):
        node.values[self.field(node, name)] = value

    def encode(self, xt):
        description = self.description.encode("latin-1")
        schema_name = self.schema_name.encode("latin-1")
        out = bytearray(b"PS")
        for text in (description, schema_name):
            out.extend(pack(">I", len(text)))
            out.extend(text)
        out.extend(pack(">HI", self.max_types, 0))
        emitted = set()
        for identity, node in self.nodes.items():
            if node.identity.target != identity:
                raise ValueError(f"Index mismatch for node {identity}")
            schema = self.schemas[node.kind]
            out.extend(pack(">H", node.kind))
            if node.kind not in emitted:
                out.extend(schema.descriptor)
                emitted.add(node.kind)
            if node.length is not None:
                out.extend(pack(">i", node.length))
            out.extend(node.identity.encode())
            for spec, value in zip(schema.fields, node.values, strict=True):
                _encode_field(out, xt, spec, node.length, value)
        out.extend(pack(">HH", 1, 1))
        out.extend(self.footer)
        return bytes(out)


def _read_value(reader, kind):
    if kind == "p":
        return Reference.read(reader)
    if kind == "l":
        return reader.byte()
    return reader.value(kind)


def _read_field(reader, spec, length):
    _, kind, count, transmitted = spec
    if count == "*":
        if not transmitted:
            return None
        if kind == "c":
            return reader.string(length)
        count = length
    elif count == 1:
        return _read_value(reader, kind)
    return [_read_value(reader, kind) for _ in range(count)]


def _encode_value(xt, kind, value):
    if kind == "p":
        return value.encode()
    if kind == "c":
        return value.encode("latin-1")
    if kind in "ul":
        return pack(">B", value)
    if kind in "nw":
        return pack(">h", xt.NULL_INT if value is None else value)
    if kind in "dt":
        return pack(">i", xt.NULL_INT if value is None else value)
    if kind == "f":
        return pack(">d", xt.NULL_DBL if value is None else value)
    if kind in VECTOR_WIDTH:
        cells = [None] * VECTOR_WIDTH[kind] if value is None else value
        if len(cells) != VECTOR_WIDTH[kind]:
            raise ValueError(f"Wrong scalar count for {kind}")
        return b"".join(_encode_value(xt, "f", cell) for cell in cells)
    raise ValueError(f"Unsupported neutral-binary kind {kind}")


def _encode_field(out, xt, spec, length, value):
    name, kind, count, transmitted = spec
    if count == "*":
        if not transmitted:
            if value is not None:
                raise ValueError(f"Field {name} has no transmitted value")
            return
        count = length
        if kind == "c":
            if len(value) != count:
                raise ValueError(f"Wrong character count for {name}")
            out.extend(value.encode("latin-1"))
            return
    elif count == 1:
        out.extend(_encode_value(xt, kind, value))
        return
    if len(value) != count:
        raise ValueError(f"Wrong array count for {name}")
    for element in value:
        out.extend(_encode_value(xt, kind, element))


def decode(xt, data):
    if not data.startswith(b"PS\0\0"):
        raise ValueError("Expected a direct neutral-binary transmit")
    reader = xt._Reader(data, True)
    header = xt._header(reader)
    if not header["embedded"] or not header["schema"].endswith("_13006"):
        raise ValueError(f"Embedded base 13006 required, found {header['schema']}")
    schemas, nodes = {}, {}
    while True:
        position = reader.p
        kind = reader.num("n")
        if kind == 1:
            if Reference.read(reader) != Reference(0):
                raise ValueError("Invalid neutral-binary terminator")
            return Graph(header["description"], header["schema"], header["max_types"],
                         schemas, nodes, data[reader.p:])
        if kind is None or not 1 < kind <= header["max_types"]:
            raise ValueError(f"Unsupported node type {kind} at offset {position}")
        if kind not in schemas:
            first_use = reader.p
            fields = xt._read_schema(reader, kind, True)
            schemas[kind] = Schema(tuple(fields), data[first_use:reader.p])
        fields = schemas[kind].fields
        length = None
        if any(count == "*" for _, _, count, _ in fields):
            length = reader.num("d")
            if length is None or not 0 <= length <= min(len(data), 10_000_000):
                raise ValueError(f"Invalid array length for node type {kind}: {length}")
        identity = Reference.read(reader)
        if identity.target <= 0 or identity.target in nodes:
            raise ValueError(f"Invalid or duplicate node identity {identity.target}")
        values = [_read_field(reader, spec, length) for spec in fields]
        nodes[identity.target] = Node(kind, identity, length, values)


def split_partition(payload):
    if len(payload) < 36:
        raise ValueError("Incomplete native partition frame")
    frame, = unpack_from("<I", payload)
    length, packed = unpack_from("<II", payload, 20)
    if (payload[4:20] != ZLB_GUID or frame != packed + 32 or frame + 4 > len(payload)
            or payload[28 + packed:frame + 4] != bytes(8)):
        raise ValueError("Inconsistent active partition framing")
    decoder = decompressobj()
    try:
        expanded = decoder.decompress(payload[28:28 + packed], length + 1)
    except ZlibError as exc:
        raise ValueError("Invalid compressed native partition frame") from exc
    if not decoder.eof or decoder.unused_data or len(expanded) != length:
        raise ValueError("Expanded partition disagrees with declared frame length")
    return expanded, payload[frame + 4:]


def _linked(graph, node, first, next_field, kind):
    visited = set()
    target = graph.value(node, first).target
    while target:
        item = graph.nodes.get(target)
        if item is None or item.kind != kind or target in visited:
            raise ValueError(f"Invalid {first} chain at node {target}")
        visited.add(target)
        yield item
        target = graph.value(item, next_field).target


def _referenced(graph, node, field, kinds):
    target = graph.value(node, field).target
    result = graph.nodes.get(target)
    if result is None or result.kind not in kinds:
        raise ValueError(f"Invalid {field} reference at node {node.identity.target}")
    return result


def _cap_circle(graph, face, body_edges):
    loops = list(_linked(graph, face, "loop", "next", 15))
    if len(loops) != 1:
        raise ValueError("Cylinder cap must have one boundary loop")
    loop, = loops
    fin = _referenced(graph, loop, "fin", {17})
    edge = _referenced(graph, fin, "edge", {16})
    if (graph.value(loop, "face").target != face.identity.target
            or graph.value(fin, "loop").target != loop.identity.target
            or graph.value(fin, "forward").target != fin.identity.target
            or graph.value(fin, "backward").target != fin.identity.target
            or edge.identity.target not in body_edges):
        raise ValueError("Cap loop does not trace to one circular body edge")
    return _referenced(graph, edge, "curve", {31})


@dataclass(frozen=True)
class CylinderRoles:
    radius: float
    depth: float
    lower_circle: Node
    upper_circle: Node
    upper_plane: Node
    wall: Node

    def upper_anchors(self):
        return ((self.upper_plane, "pvec"), (self.upper_circle, "centre"), (self.wall, "pvec"))


def cylinder_roles(graph):
    bodies = [node for node in graph.nodes.values() if node.kind == 12]
    if len(bodies) != 1:
        raise ValueError("Expected one cylinder body")
    solid, = bodies
    if graph.value(solid, "body_type") != 1:
        raise ValueError("Cylinder must be a solid")
    shells = list(_linked(graph, solid, "shell", "next", 13))
    if len(shells) != 1:
        raise ValueError("Expected one owning shell")
    shell, = shells
    faces = list(_linked(graph, shell, "face", "next", 14))
    body_edges = {node.identity.target for node in _linked(graph, solid, "edge", "next", 16)}
    if len(faces) != 3 or len(body_edges) != 2:
        raise ValueError("Expected three faces and two circular body edges")
    surface_faces = [(_referenced(graph, face, "surface", {50, 51}), face) for face in faces]
    caps = [(surface, face) for surface, face in surface_faces if surface.kind == 50]
    walls = [surface for surface, _ in surface_faces if surface.kind == 51]
    if len(caps) != 2 or len(walls) != 1:
        raise ValueError("Expected two plane caps and one cylinder wall")
    cylinder, = walls
    caps.sort(key=lambda item: graph.value(item[0], "pvec")[2])
    planes = [surface for surface, _ in caps]
    circles = [_cap_circle(graph, face, body_edges) for _, face in caps]
    lower, upper = [graph.value(node, "pvec") for node in planes]
    centres = [graph.value(node, "centre") for node in circles]
    vectors = [graph.value(node, "normal") for node in planes + circles]
    vectors.append(graph.value(cylinder, "axis"))
    radius = graph.value(cylinder, "radius")
    if (lower != [0.0, 0.0, 0.0] or upper[:2] != [0.0, 0.0]
            or upper[2] <= 0 or centres != [lower, upper]
            or graph.value(cylinder, "pvec") != upper
            or any(vector not in ([0.0, 0.0, 1.0], [0.0, 0.0, -1.0]) for vector in vectors)
            or radius <= 0 or any(graph.value(node, "radius") != radius for node in circles)):
        raise ValueError("Expected the axis-aligned, origin-centered cylinder cap layout")
    return CylinderRoles(radius, upper[2], circles[0], circles[1], planes[1], cylinder)


def primary_from_partition(payload):
    expanded, _ = split_partition(payload)
    return expanded


def edit_partition(xt, payload, before, after):
    primary, delta = split_partition(payload)
    if len(primary) != PRIMARY_SIZE:
        raise ValueError("Unsupported primary partition length")
    graph = decode(xt, primary)
    if graph.schema_name != SCHEMA or len(graph.nodes) != NODE_COUNT or graph.encode(xt) != primary:
        raise ValueError("Unsupported primary partition schema or node inventory")
    roles = cylinder_roles(graph)
    if roles.radius != 0.01 or roles.depth != before:
        raise ValueError("Unexpected source cylinder radius or depth")
    changed = []
    for node, field in roles.upper_anchors():
        changed.append((node.identity.target, field, graph.value(node, field), [0.0, 0.0, after]))
        graph.set_value(node, field, [0.0, 0.0, after])
    encoded = graph.encode(xt)
    reread = cylinder_roles(decode(xt, encoded))
    if len(encoded) != len(primary) or (reread.radius, reread.depth) != (0.01, after):
        raise ValueError("Edited cylinder dimensions did not survive typed readback")
    independent = xt.parse(encoded, binary=True)
    for identity, field, _, point in changed:
        if independent.nodes[identity].f[field] != point:
            raise ValueError("Independent Parasolid reader did not recover the edited anchor")
    packed = compress(encoded, 9)
    frame = pack("<I", len(packed) + 32) + ZLB_GUID + pack("<II", len(encoded), len(packed))
    result = frame + packed + bytes(8) + delta
    if primary_from_partition(result) != encoded:
        raise ValueError("Edited partition frame did not retain the typed transmit")
    return result, {
        "schema": SCHEMA,
        "primary_bytes": len(encoded),
        "node_count": len(graph.nodes),
        "changed_anchors": [
            {"node": identity, "field": field, "before_m": old, "after_m": new}
            for identity, field, old, new in changed
        ],
        "delta_bytes_preserved": len(delta),
    }
