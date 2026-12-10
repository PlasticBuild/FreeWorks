# SPDX-License-Identifier: LGPL-2.1-or-later
"""Decode and re-emit a typed neutral-binary Parasolid 13006 graph."""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import math
from pathlib import Path
from runpy import run_path
from struct import pack, unpack_from
import zlib


WORK = Path(__file__).resolve().parent
ZLB_GUID = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")
PARTITION = "Contents/Config-0-Partition"
VECTOR_WIDTH = {"v": 3, "h": 3, "i": 2, "b": 6}


def load_xt(path):
    spec = spec_from_file_location("sw2fc_xt", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Unable to load sw2fc.xt from {path}")
    xt = module_from_spec(spec)
    spec.loader.exec_module(xt)
    return xt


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
            raise ValueError(f"Field {name} not unique in node {node.identity.target}")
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
                raise ValueError(f"index mismatch for node {identity}")
            schema = self.schemas[node.kind]
            out.extend(pack(">H", node.kind))
            if node.kind not in emitted:
                out.extend(schema.descriptor)
                emitted.add(node.kind)
            if node.length is not None:
                out.extend(pack(">i", node.length))
            out.extend(node.identity.encode())
            for spec, value in zip(schema.fields, node.values, strict=True):
                encode_field(out, xt, spec, node.length, value)
        out.extend(pack(">HH", 1, 1))
        out.extend(self.footer)
        return bytes(out)


def read_value(reader, kind):
    if kind == "p":
        return Reference.read(reader)
    if kind == "l":
        # A logical's exact numeric flag remains useful even when nonbinary.
        return reader.byte()
    return reader.value(kind)


def read_field(reader, spec, length):
    _, kind, count, transmitted = spec
    if count == "*":
        if not transmitted:
            return None
        if kind == "c":
            return reader.string(length)
        count = length
    elif count == 1:
        return read_value(reader, kind)
    return [read_value(reader, kind) for _ in range(count)]


def encode_value(xt, kind, value):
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
        width = VECTOR_WIDTH[kind]
        cells = [None] * width if value is None else value
        if len(cells) != width:
            raise ValueError(f"wrong scalar count for {kind}")
        return b"".join(encode_value(xt, "f", cell) for cell in cells)
    raise ValueError(f"unsupported neutral-binary kind {kind}")


def encode_field(out, xt, spec, length, value):
    name, kind, count, transmitted = spec
    if count == "*":
        if not transmitted:
            if value is not None:
                raise ValueError(f"field {name} has no transmitted value")
            return
        count = length
        if kind == "c":
            if len(value) != count:
                raise ValueError(f"wrong character count for {name}")
            out.extend(value.encode("latin-1"))
            return
    elif count == 1:
        out.extend(encode_value(xt, kind, value))
        return
    if len(value) != count:
        raise ValueError(f"wrong array count for {name}")
    for element in value:
        out.extend(encode_value(xt, kind, element))


def decode(xt, data):
    if not data.startswith(b"PS\0\0"):
        raise ValueError("expected a direct neutral-binary transmit")
    reader = xt._Reader(data, True)
    header = xt._header(reader)
    if not header["embedded"] or not header["schema"].endswith("_13006"):
        raise ValueError(f"embedded base 13006 required, found {header['schema']}")

    schemas, nodes = {}, {}
    while True:
        position = reader.p
        kind = reader.num("n")
        if kind == 1:
            if Reference.read(reader) != Reference(0):
                raise ValueError("invalid neutral-binary terminator")
            return Graph(header["description"], header["schema"], header["max_types"],
                         schemas, nodes, data[reader.p:])
        if kind is None or not 1 < kind <= header["max_types"]:
            raise ValueError(f"unsupported node type {kind} at offset {position}")
        if kind not in schemas:
            first_use = reader.p
            fields = xt._read_schema(reader, kind, True)
            schemas[kind] = Schema(tuple(fields), data[first_use:reader.p])
        fields = schemas[kind].fields
        length = None
        if any(count == "*" for _, _, count, _ in fields):
            length = reader.num("d")
            if length is None or not 0 <= length <= min(len(data), 10_000_000):
                raise ValueError(f"invalid array length for node type {kind}: {length}")
        identity = Reference.read(reader)
        if identity.target <= 0 or identity.target in nodes:
            raise ValueError(f"invalid or duplicate node identity {identity.target}")
        values = [read_field(reader, spec, length) for spec in fields]
        nodes[identity.target] = Node(kind, identity, length, values)


def partition_from_part(path):
    api = run_path(str(WORK / "standalone-feature-writer.py"))
    payload = api["read_archive"](path).streams[PARTITION].expanded
    record, = unpack_from("<I", payload)
    size, compressed_size = unpack_from("<II", payload, 20)
    if payload[4:20] != ZLB_GUID or 32 + compressed_size > record or record > len(payload):
        raise ValueError("unexpected first partition compression record")
    decoder = zlib.decompressobj()
    data = decoder.decompress(payload[28:28 + compressed_size], size + 1)
    if len(data) != size or not decoder.eof or decoder.unused_data:
        raise ValueError("partition compressed/expanded lengths do not match")
    return data


def verify(xt, paths):
    for path in paths:
        original = partition_from_part(path) if path.suffix.lower() == ".sldprt" else path.read_bytes()
        graph = decode(xt, original)
        encoded = graph.encode(xt)
        if encoded != original:
            difference = next((i for i, (a, b) in enumerate(zip(original, encoded)) if a != b),
                              min(len(original), len(encoded)))
            raise ValueError(f"{path.name}: typed round trip differs at byte {difference} "
                             f"({len(original)} source, {len(encoded)} emitted)")
        independent = xt.parse(encoded, binary=True)
        if list(independent.nodes) != list(graph.nodes):
            raise ValueError(f"{path.name}: independent reader's node identifiers differ")
        print(f"{path.name}: {len(encoded)} byte-identical bytes, {len(graph.nodes)} typed nodes, "
              f"{len(graph.schemas)} effective schemas, {len(graph.footer)} footer bytes, "
              f"sha256={sha256(encoded).hexdigest()}", flush=True)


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


def linked_nodes(graph, node, first, next_field, kind):
    visited = set()
    target = graph.value(node, first).target
    while target:
        item = graph.nodes.get(target)
        if item is None or item.kind != kind or target in visited:
            raise ValueError(f"invalid {first} chain at node {target}")
        visited.add(target)
        yield item
        target = graph.value(item, next_field).target


def referenced_node(graph, node, field, kinds):
    target = graph.value(node, field).target
    result = graph.nodes.get(target)
    if result is None or result.kind not in kinds:
        raise ValueError(f"invalid {field} reference at node {node.identity.target}")
    return result


def cap_circle(graph, face, body_edges):
    loops = list(linked_nodes(graph, face, "loop", "next", 15))
    if len(loops) != 1:
        raise ValueError("cylinder cap must have one boundary loop")
    loop, = loops
    fin = referenced_node(graph, loop, "fin", {17})
    edge = referenced_node(graph, fin, "edge", {16})
    if (graph.value(loop, "face").target != face.identity.target
            or graph.value(fin, "loop").target != loop.identity.target
            or graph.value(fin, "forward").target != fin.identity.target
            or graph.value(fin, "backward").target != fin.identity.target
            or edge.identity.target not in body_edges):
        raise ValueError("the cap loop does not trace to one circular body edge")
    return referenced_node(graph, edge, "curve", {31})


def cylinder_roles(graph, *, direction=(0, 0, 1)):
    axes = [index for index, component in enumerate(direction) if component in (-1, 1)]
    if len(direction) != 3 or len(axes) != 1 or any(component not in (-1, 0, 1) for component in direction):
        raise ValueError("expected a signed coordinate direction for the cylinder")
    axis, = axes
    sense = direction[axis]
    bodies = [node for node in graph.nodes.values() if node.kind == 12]
    if len(bodies) != 1:
        raise ValueError("expected one cylinder body")
    solid, = bodies
    if graph.value(solid, "body_type") != 1:
        raise ValueError("cylinder must be a solid")
    shells = list(linked_nodes(graph, solid, "shell", "next", 13))
    if len(shells) != 1:
        raise ValueError("expected one owning shell")
    shell, = shells
    faces = list(linked_nodes(graph, shell, "face", "next", 14))
    body_edges = {node.identity.target for node in linked_nodes(graph, solid, "edge", "next", 16)}
    if len(faces) != 3 or len(body_edges) != 2:
        raise ValueError("expected three faces and two circular body edges")
    surface_faces = [(referenced_node(graph, face, "surface", {50, 51}), face) for face in faces]
    caps = [(surface, face) for surface, face in surface_faces if surface.kind == 50]
    walls = [surface for surface, _ in surface_faces if surface.kind == 51]
    if len(caps) != 2 or len(walls) != 1:
        raise ValueError("expected two plane cap faces and one cylinder wall")
    cylinder, = walls
    caps.sort(key=lambda item: graph.value(item[0], "pvec")[axis] * sense)
    planes = [surface for surface, _ in caps]
    circles = [cap_circle(graph, face, body_edges) for _, face in caps]
    lower, upper = [graph.value(node, "pvec") for node in planes]
    circ_centres = [graph.value(node, "centre") for node in circles]
    vectors = [graph.value(node, "normal") for node in planes + circles]
    vectors.append(graph.value(cylinder, "axis"))
    radius = graph.value(cylinder, "radius")
    depth = upper[axis] * sense
    if (lower != [0.0, 0.0, 0.0] or upper != [component * depth for component in direction]
            or depth <= 0 or circ_centres != [lower, upper]
            or graph.value(cylinder, "pvec") != upper
            or any(any(value != 0 for index, value in enumerate(vector) if index != axis)
                   or not math.isclose(abs(vector[axis]), 1.0, abs_tol=2e-15, rel_tol=0)
                   for vector in vectors)
            or radius <= 0 or any(graph.value(node, "radius") != radius for node in circles)):
        raise ValueError("expected the axis-aligned, origin-centered cylinder cap layout")
    return CylinderRoles(radius, depth, circles[0], circles[1], planes[1], cylinder)


def cylinder_limits(graph):
    roles = cylinder_roles(graph)
    return roles.radius, roles.depth, roles.upper_anchors()


def _reverse_cylinder_boundary(graph, roles):
    faces = [node for node in graph.nodes.values() if node.kind == 14]
    fins = [node for node in graph.nodes.values() if node.kind == 17]
    edges = [node for node in graph.nodes.values() if node.kind == 16]
    if (len(faces), len(fins), len(edges)) != (3, 4, 2):
        raise ValueError("unexpected topology for reversing a cylinder")
    for edge in edges:
        current = referenced_node(graph, edge, "fin", {17})
        opposite = referenced_node(graph, current, "other", {17})
        if (graph.value(current, "sense") != "+" or graph.value(opposite, "sense") != "-"
                or graph.value(opposite, "edge") != edge.identity):
            raise ValueError("unexpected circular edge orientation")
        graph.set_value(edge, "fin", opposite.identity)
    for node in (*faces, *fins, roles.wall):
        sense = graph.value(node, "sense")
        if sense not in ("+", "-"):
            raise ValueError("unexpected cylinder boundary sense")
        graph.set_value(node, "sense", "-" if sense == "+" else "+")
    for name in ("axis", "x_axis"):
        graph.set_value(roles.wall, name, [-value for value in graph.value(roles.wall, name)])


def resize_cylinder(xt, data, radius, depth, *, expected_before=None, direction=(0, 0, 1), reversed_output=False):
    if not all(math.isfinite(value) and value > 0 for value in (radius, depth)):
        raise ValueError("cylinder radius and height must both be positive and finite")
    graph = decode(xt, data)
    roles = cylinder_roles(graph, direction=direction)
    if expected_before is not None and (roles.radius, roles.depth) != expected_before:
        raise ValueError("unexpected source cylinder dimensions")
    if reversed_output:
        _reverse_cylinder_boundary(graph, roles)
        direction = tuple(-component for component in direction)
    for node in (roles.lower_circle, roles.upper_circle, roles.wall):
        graph.set_value(node, "radius", radius)
    for node, name in roles.upper_anchors():
        graph.set_value(node, name, [component * depth for component in direction])
    encoded = graph.encode(xt)
    reread = cylinder_roles(decode(xt, encoded), direction=direction)
    if (reread.radius, reread.depth) != (radius, depth):
        raise ValueError("edited cylinder dimensions did not survive re-reading")
    return encoded


def edit_cylinder_depth(xt, source, depth_mm, partition_output, geometry_part):
    if not math.isfinite(depth_mm) or depth_mm <= 0:
        raise ValueError("positive finite height in millimeters required")
    graph = decode(xt, partition_from_part(source))
    radius, old_depth, top_anchors = cylinder_limits(graph)
    depth = depth_mm / 1000
    for node, name in top_anchors:
        graph.set_value(node, name, [0.0, 0.0, depth])
    encoded = graph.encode(xt)
    if cylinder_limits(decode(xt, encoded))[:2] != (radius, depth):
        raise ValueError("typed cylinder depth did not survive re-reading")
    independent = xt.parse(encoded, binary=True)
    for node, name in top_anchors:
        if independent.nodes[node.identity.target].f[name] != [0.0, 0.0, depth]:
            raise ValueError("sw2fc did not recover the edited anchor")
    with partition_output.open("xb") as file:
        file.write(encoded)
    print(f"{partition_output.name}: height {1000 * old_depth:g} -> {depth_mm:g} mm, "
          f"radius {1000 * radius:g} mm, {len(top_anchors)} typed analytic anchors moved")

    if geometry_part is not None:
        # This carrier is solely for an independent read of the altered solid.
        # Its existing SOLIDWORKS feature-history bytes are unchanged.
        api = run_path(str(WORK / "standalone-feature-writer.py"))
        archive = api["read_archive"](source)
        existing = archive.streams[PARTITION].expanded
        record, = unpack_from("<I", existing)
        if existing[record - 4:record + 4] != b"\0" * 8:
            raise ValueError("unrecognized partition wrapper boundary")
        packed = zlib.compress(encoded)
        wrapper = (pack("<I", len(packed) + 32) + ZLB_GUID
                   + pack("<II", len(encoded), len(packed)) + packed
                   + b"\0" * 8 + existing[record + 4:])
        carrier = api["rewrite_archive"](archive, {PARTITION: wrapper}, relocate=True)
        with geometry_part.open("xb") as file:
            file.write(carrier)
        if partition_from_part(geometry_part) != encoded:
            raise ValueError("geometry test carrier did not retain the edited partition")
        print(f"{geometry_part.name}: geometry-read carrier with original history")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--xt", required=True, type=Path, help="installed LGPL sw2fc/xt.py")
    parser.add_argument("--cylinder-depth-mm", type=float)
    parser.add_argument("--partition-out", type=Path)
    parser.add_argument("--geometry-part-out", type=Path, help="optional solid-read test carrier")
    parser.add_argument("parts", nargs="+", type=Path)
    args = parser.parse_args()
    xt = load_xt(args.xt)
    if args.cylinder_depth_mm is None:
        if args.partition_out or args.geometry_part_out:
            parser.error("output paths require --cylinder-depth-mm")
        verify(xt, args.parts)
    else:
        if (len(args.parts) != 1 or args.parts[0].suffix.lower() != ".sldprt"
                or args.partition_out is None):
            parser.error("cylinder editing requires one SLDPRT and --partition-out")
        edit_cylinder_depth(xt, args.parts[0], args.cylinder_depth_mm,
                            args.partition_out, args.geometry_part_out)


if __name__ == "__main__":
    main()
