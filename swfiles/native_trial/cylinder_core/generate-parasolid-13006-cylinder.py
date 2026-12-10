# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate a Parasolid 13006 cylinder using only dimensions and schema."""

from argparse import ArgumentParser
from enum import IntEnum
from hashlib import sha256
import math
from pathlib import Path
from runpy import run_path
from struct import pack
import sys
import zlib


GRAPH = run_path(str(Path(__file__).with_name("parasolid-13006-graph.py")))
Reference = GRAPH["Reference"]
Schema = GRAPH["Schema"]
Node = GRAPH["Node"]
Graph = GRAPH["Graph"]
SCHEMA_NAME = "SCH_3501256_35102_13006"
DESCRIPTION = ": TRANSMIT FILE (partition) created by modeller version 3501256"
SCHEMA_MAX_TYPE = 231


class Role(IntEnum):
    WORLD = 1
    BODY = 2
    SOLID_SHELL = 3
    VOID_SHELL = 4
    VOID_REGION = 5
    SOLID_REGION = 6
    WALL_FACE = 7
    TOP_FACE = 8
    BOTTOM_FACE = 9
    WALL_UPPER_LOOP = 10
    WALL_LOWER_LOOP = 11
    TOP_CAP_LOOP = 12
    BOTTOM_CAP_LOOP = 13
    TOP_CAP_FIN = 14
    TOP_WALL_FIN = 15
    BOTTOM_CAP_FIN = 16
    BOTTOM_WALL_FIN = 17
    TOP_EDGE = 18
    BOTTOM_EDGE = 19
    CYLINDER = 20
    TOP_PLANE = 21
    BOTTOM_PLANE = 22
    TOP_CIRCLE = 23
    BOTTOM_CIRCLE = 24


# Schema edit declarations only. These encode field names, pointer classes
# and extents, with no retained node identities or geometry values.
MESH_FIELDS = (("mesh", 0x03EE), ("polyline", 0x03F0))
INDEX_MAP_FIELDS = (("index_map_offset", "d"), ("index_map", 0x0052))
TAIL_FIELDS = (("schema_embedding_map", 0x0052), ("mesh_offset_data", 0x00CE))
SCHEMA_EDITS = {
    101: (
        {"alive": MESH_FIELDS + (("lattice", 0x00DE),), "highest_id": (("attdef_list", 0x004A),)},
        {},
        INDEX_MAP_FIELDS + TAIL_FIELDS,
    ),
    12: (
        {"surface": (("lattice", 0x00DE),), "key": MESH_FIELDS,
         "boundary_surface": (("boundary_lattice", 0x00DE),),
         "region": (("boundary_mesh", 0x03EE), ("boundary_polyline", 0x03F0))},
        {"owner": 0x0410},
        INDEX_MAP_FIELDS + (("node_id_index_map", 0x0052), TAIL_FIELDS[0],
                            ("child", 0x000C), ("lowest_node_id", "d"), TAIL_FIELDS[1]),
    ),
    19: ({"type": (("frame", 0x00E6),)}, {}, (("owner", 0x000C),)),
}


def field_descriptor(name, kind):
    token = name.encode("ascii")
    if isinstance(kind, int):
        encoding = pack(">HH", kind, 1)
    else:
        encoding = pack(">HHB", 0, 1, 1) + kind.encode("ascii")
    return bytes([len(token)]) + token + encoding


def make_schema(xt, kind):
    if kind not in SCHEMA_EDITS:
        fields = tuple((name, cell, count, True) for name, cell, count in xt.BASE[kind])
        return Schema(fields, b"\xff")
    inserts, replacements, additions = SCHEMA_EDITS[kind]
    fields = xt.BASE[kind]
    count = len(fields) + sum(map(len, inserts.values())) + len(additions)
    descriptor = bytearray([count])
    for name, _, _ in fields:
        for new_name, new_kind in inserts.get(name, ()):
            descriptor.extend(b"I" + field_descriptor(new_name, new_kind))
        if name in replacements:
            descriptor.extend(b"DI" + field_descriptor(name, replacements[name]))
        else:
            descriptor.extend(b"C")
    for new_name, new_kind in additions:
        descriptor.extend(b"A" + field_descriptor(new_name, new_kind))
    descriptor.extend(b"Z")
    reader = xt._Reader(bytes(descriptor), True)
    fields = xt._read_schema(reader, kind, True)
    if reader.p != len(descriptor):
        raise ValueError(f"schema for type {kind} is not self-consistent")
    return Schema(tuple(fields), bytes(descriptor))


def generate(xt, radius_mm, depth_mm):
    if not all(math.isfinite(value) and value > 0 for value in (radius_mm, depth_mm)):
        raise ValueError("positive finite radius and depth required")
    radius, depth = radius_mm / 1000, depth_mm / 1000
    bottom, top = (0.0, 0.0, 0.0), (0.0, 0.0, depth)
    up, down = (0.0, 0.0, 1.0), (0.0, 0.0, -1.0)
    x, negative_x = (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0)
    R = Role
    defaults = {"p": 0, "d": 0, "u": 0, "l": 0, "f": None}
    schemas, nodes = {}, {}

    def add(role, kind, **operands):
        if kind not in schemas:
            schemas[kind] = make_schema(xt, kind)
        values = []
        for name, cell, count, transmit in schemas[kind].fields:
            if count != 1 or not transmit:
                raise ValueError(f"non-scalar field {name} in analytic cylinder recipe")
            if name == "node_id":
                value = int(role)
            elif name in operands:
                value = operands.pop(name)
            else:
                value = defaults[cell]
            values.append(Reference(int(value)) if cell == "p" else value)
        if operands or int(role) in nodes:
            raise ValueError(f"invalid operands {operands} for {role.name}")
        nodes[int(role)] = Node(kind, Reference(int(role)), None, values)

    add(R.WORLD, 101, body=R.BODY, alive=1, highest_id=len(R), current_id=len(R))
    add(R.BODY, 12, highest_node_id=len(R), owner=R.WORLD, res_size=1000.0,
        res_linear=1e-8, state=1, body_type=1, nom_geom_state=1, shell=R.SOLID_SHELL,
        region=R.VOID_REGION, edge=R.TOP_EDGE, boundary_surface=R.CYLINDER,
        boundary_curve=R.BOTTOM_CIRCLE)
    add(R.SOLID_SHELL, 13, body=R.BODY, face=R.WALL_FACE, region=R.SOLID_REGION)
    add(R.VOID_SHELL, 13, region=R.VOID_REGION, front_face=R.WALL_FACE)
    add(R.VOID_REGION, 19, body=R.BODY, next=R.SOLID_REGION, shell=R.VOID_SHELL, type="V")
    add(R.SOLID_REGION, 19, body=R.BODY, previous=R.VOID_REGION, shell=R.SOLID_SHELL, type="S")

    face_chain = (
        (R.WALL_FACE, R.WALL_UPPER_LOOP, R.CYLINDER, "-"),
        (R.TOP_FACE, R.TOP_CAP_LOOP, R.TOP_PLANE, "+"),
        (R.BOTTOM_FACE, R.BOTTOM_CAP_LOOP, R.BOTTOM_PLANE, "-"),
    )
    for i, (face, loop, surface, sense) in enumerate(face_chain):
        previous = face_chain[i - 1][0] if i else 0
        following = face_chain[i + 1][0] if i + 1 < len(face_chain) else 0
        add(face, 14, shell=R.SOLID_SHELL, front_shell=R.VOID_SHELL, loop=loop,
            surface=surface, sense=sense, next=following, previous=previous,
            next_front=following, previous_front=previous)

    caps = (
        (R.TOP_FACE, R.TOP_CAP_LOOP, R.TOP_CAP_FIN, R.WALL_UPPER_LOOP, R.TOP_WALL_FIN,
         R.TOP_EDGE, R.TOP_CIRCLE, top, "+", R.WALL_LOWER_LOOP),
        (R.BOTTOM_FACE, R.BOTTOM_CAP_LOOP, R.BOTTOM_CAP_FIN, R.WALL_LOWER_LOOP,
         R.BOTTOM_WALL_FIN, R.BOTTOM_EDGE, R.BOTTOM_CIRCLE, bottom, "-", 0),
    )
    for face, cap_loop, cap_fin, wall_loop, wall_fin, edge, circle, point, sense, tail in caps:
        add(cap_loop, 15, fin=cap_fin, face=face)
        add(wall_loop, 15, fin=wall_fin, face=R.WALL_FACE, next=tail)
        opposite = "-" if sense == "+" else "+"
        add(cap_fin, 17, loop=cap_loop, forward=cap_fin, backward=cap_fin,
            other=wall_fin, edge=edge, sense=sense)
        add(wall_fin, 17, loop=wall_loop, forward=wall_fin, backward=wall_fin,
            other=cap_fin, edge=edge, sense=opposite)
        is_top = face == R.TOP_FACE
        add(edge, 16, owner=R.BODY, curve=circle, fin=cap_fin if is_top else wall_fin,
            next=R.BOTTOM_EDGE if is_top else 0, previous=0 if is_top else R.TOP_EDGE)
        add(circle, 31, owner=edge, centre=point, normal=up, x_axis=x, radius=radius,
            sense="+", previous=R.BOTTOM_CIRCLE if is_top else 0,
            next=0 if is_top else R.TOP_CIRCLE)

    add(R.CYLINDER, 51, owner=R.WALL_FACE, next=R.BOTTOM_PLANE, sense="-",
        pvec=top, axis=down, radius=radius, x_axis=negative_x)
    add(R.BOTTOM_PLANE, 50, owner=R.BOTTOM_FACE, previous=R.CYLINDER,
        next=R.TOP_PLANE, pvec=bottom, normal=up, x_axis=x, sense="+")
    add(R.TOP_PLANE, 50, owner=R.TOP_FACE, previous=R.BOTTOM_PLANE,
        pvec=top, normal=up, x_axis=x, sense="+")

    if set(nodes) != set(R):
        raise ValueError("incomplete cylinder topology")
    graph = Graph(DESCRIPTION, SCHEMA_NAME, SCHEMA_MAX_TYPE, schemas, nodes, b"")
    data = graph.encode(xt)
    reread = GRAPH["decode"](xt, data)
    if GRAPH["cylinder_limits"](reread)[:2] != (radius, depth) or reread.encode(xt) != data:
        raise ValueError("generated topology does not re-read with the expected dimensions")
    return data


def geometry_carrier(data):
    """Build an independent one-stream SLDPRT for measurement by Cadmpeg."""
    zlb = zlib.compress(data, 9)
    member = (pack("<I", len(zlb) + 32) + GRAPH["ZLB_GUID"]
              + pack("<II", len(data), len(zlb)) + zlb + b"\0" * 8)
    name = bytes((byte << 4 | byte >> 4) & 255 for byte in GRAPH["PARTITION"].encode())
    crc = zlib.crc32(member)
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = compressor.compress(member) + compressor.flush()
    file_id, local_signature, central_signature, root_signature = (
        sha256(item + data).digest()[:4] for item in (b"file", b"local", b"central", b"root")
    )
    outer = file_id + pack(">I", 4)
    local = (local_signature + pack("<3H4I2H", 20, 6, 8, 32, crc, len(packed),
                                   len(member), len(name), 0) + name + packed)
    central = (central_signature + pack("<4H4I5H2I", 0, 20, 6, 8, 32, crc,
                                       len(packed), len(member), len(name),
                                       0, 0, 0, 0, 0, 0) + name)
    footer = root_signature + pack("<4H2IH", 0, 0, 1, 1, len(central), len(local), 0)
    return outer + local + central + footer


def transmit_file(xt, partition, filename):
    """Build the standalone transmit envelope for one generated body."""
    graph = GRAPH["decode"](xt, partition)
    world = graph.nodes.pop(Role.WORLD)
    if world.kind != 101 or next(iter(graph.nodes.values())).kind != 12:
        raise ValueError("Expected a single rooted cylinder body")
    graph.description = ": TRANSMIT FILE created by modeller version 3501256"
    payload = graph.encode(xt)
    if not filename.isascii() or any(token in filename for token in (";", "\n", "\r")):
        raise ValueError("The binary transmit filename must be plain ASCII")
    stem = Path(filename).stem
    lines = (
        "**ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz**************************",
        r"""**PARASOLID !"#$%&'()*+,-./:;<=>?@[\]^_`{|}~0123456789**************************""",
        "**PART1;",
        "MC=AMD64;",
        "MC_MODEL=unknown;",
        "MC_ID=unknown;",
        "OS=unknown;",
        "OS_RELEASE=unknown;",
        "FRU=Parasolid Version 35.1, build 256;",
        "APPL=FreeWorks;",
        "SITE=;",
        "USER=unknown;",
        "FORMAT=binary;",
        "GUISE=transmit;",
        f"KEY={stem};",
        f"FILE={filename};",
        "DATE=Thu Jan 01 00:00:00 1970;",
        "**PART2;",
        "SCH=SCH_3501256_35102;",
        "USFLD_SIZE=0;",
        "**PART3;",
        "**END_OF_HEADER*****************************************************************",
    )
    return ("\n".join(lines) + "\n").encode("ascii") + payload


def block_cad_sources(event, args):
    if event != "open" or isinstance(args[0], int):
        return
    name, mode, _ = args
    if mode and "r" in mode and Path(name).suffix.lower() in {".sldprt", ".x_b", ".x_t", ".fcstd"}:
        raise RuntimeError(f"building a fresh graph cannot read CAD source {name}")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--xt", required=True, type=Path)
    parser.add_argument("--radius-mm", required=True, type=float)
    parser.add_argument("--depth-mm", required=True, type=float)
    parser.add_argument("--geometry-carrier", type=Path)
    parser.add_argument("--transmit-file", type=Path)
    parser.add_argument("partition", type=Path)
    args = parser.parse_args()
    sys.addaudithook(block_cad_sources)
    xt = GRAPH["load_xt"](args.xt)
    data = generate(xt, args.radius_mm, args.depth_mm)
    with args.partition.open("xb") as file:
        file.write(data)
    if args.geometry_carrier is not None:
        with args.geometry_carrier.open("xb") as file:
            file.write(geometry_carrier(data))
    if args.transmit_file is not None:
        with args.transmit_file.open("xb") as file:
            file.write(transmit_file(xt, data, args.transmit_file.name))
    print(f"{args.partition}: {len(Role)} new topology/geometry nodes, {len(data)} bytes, "
          f"sha256={sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
