# SPDX-License-Identifier: LGPL-2.1-or-later
"""Trim the twelve periodic walls of the qualified full-turn 608 bearing."""
from collections import defaultdict
from math import cos, dist, radians, sin

from .native_bearing_cap_attributes import apply_caps, supports_sector_angle
from .native_bearing_full_rollback import rewrite_rollback
from .native_body_position import codecs, require
from .native_cylinder_2022_parasolid import split_partition
from .sw2fc import xt


class _Sector:
    def __init__(self, graph, codec):
        self.graph = graph
        self.codec = codec
        self.body, = self.ids(12)
        self.next_index = max(graph.nodes) + 16
        self.local_id = self.value(self.body, "highest_node_id")

    def ids(self, kind):
        return [i for i, node in self.graph.nodes.items() if node.kind == kind]

    def value(self, index, field):
        return self.graph.value(self.graph.nodes[index], field)

    def put(self, index, field, value):
        self.graph.set_value(self.graph.nodes[index], field, value)

    def target(self, index, field):
        return self.value(index, field).target

    def link(self, index, field, dest):
        self.put(index, field, self.codec["Reference"](dest))

    def new(self, kind, **record):
        graph = self.graph
        if kind not in graph.schemas:
            require(kind in (18,29,30), "Unexpected new bearing record type")
            reader = xt._Reader(b"\xff", True)
            fields = tuple(xt._read_schema(reader, kind, True))
            require(reader.p == 1, "Unknown base schema for a new bearing record")
            graph.schemas[kind] = self.codec["Schema"](fields, b"\xff")
        values = []
        for field, fmt, count, transmitted in graph.schemas[kind].fields:
            require(count == 1 and transmitted, "Unknown variable field in bearing sector topology")
            value = record.pop(field, None)
            if field == "node_id":
                self.local_id += 1
                value = self.local_id
            if fmt == "p":
                value = self.codec["Reference"](value or 0)
            elif fmt == "c":
                require(value in ("+","-"), "Missing orientation on a bearing boundary")
            elif fmt == "v":
                require(value is not None and len(value) == 3, "Missing bearing geometry vector")
            elif value is None:
                require(fmt == "f" and field == "tolerance", "Missing field in a new bearing record")
            values.append(value)
        require(not record, "Unserialized bearing node fields")
        index = self.next_index
        self.next_index += 1
        graph.nodes[index] = self.codec["Node"](kind, self.codec["Reference"](index), None, values)
        return index

    def prepend(self, owner, head, previous, following, item):
        old = self.target(owner, head)
        self.link(item, following, old)
        if old:
            self.link(old, previous, item)
        self.link(owner, head, item)

    def loop(self, boundary, fins):
        self.link(boundary, "fin", fins[0])
        for i, fin in enumerate(fins):
            self.link(fin, "loop", boundary)
            self.link(fin, "backward", fins[i-1])
            self.link(fin, "forward", fins[(i+1) % len(fins)])

    def trim(self, angle, profile):
        body = self.body
        walls = self.ids(14)
        require(len(walls) == 12 and len(self.ids(16)) == 12 and not self.ids(18),
                "Expected twelve full bearing walls and twelve closed circular rims")
        vertices, positions, section = {}, {}, {}
        for edge in self.ids(16):
            circle = self.target(edge,"curve")
            x, y, z = self.value(circle,"centre")
            radius = self.value(circle,"radius")
            require(self.graph.nodes[circle].kind == 31 and abs(y)+abs(z) < 1e-12 and
                    abs(self.value(circle,"normal")[0]+1) < 1e-12 and radius > 0,
                    "Unrecognized circular bearing edge")
            section[edge] = (x,radius)
            for end, phase in enumerate((0., angle)):
                point = [x, radius*sin(phase), -radius*cos(phase)]
                key = (end, edge)
                positions[key] = point
                vertex = self.new(18, owner=body)
                coord = self.new(29, owner=vertex, pvec=point)
                self.link(vertex, "point", coord)
                self.prepend(body, "vertex", "previous", "next", vertex)
                self.prepend(body, "boundary_point", "previous", "next", coord)
                vertices[key] = vertex

        unused_loops = []
        borders = ({}, {})
        incident = defaultdict(list)
        remaining = set(range(len(profile)))
        require(len(remaining) == len(walls), "The bearing sketch and full-turn walls do not correspond")
        for face in walls:
            first = self.target(face,"loop")
            second = self.target(first,"next")
            require(second and not self.target(second,"next"), "Unrecognized full bearing wall boundary")
            fins = [self.target(boundary, "fin") for boundary in (first,second)]
            require({self.value(fin,"sense") for fin in fins} == {"+","-"}, "Unoriented bearing rim")
            negative, positive = sorted(fins, key=lambda fin: self.value(fin,"sense") == "+")
            a, b = self.target(negative,"edge"), self.target(positive,"edge")
            require(a != b and (0,a) in vertices and (0,b) in vertices, "Missing native bearing rim")
            matches = [(i,start) for i in remaining for start,finish in ((a,b),(b,a))
                       if dist(profile[i][0],section[start]) < 2e-12 and
                       dist(profile[i][1],section[finish]) < 2e-12]
            require(len(matches) == 1, "No unique source sketch segment produces this bearing wall")
            segment, origin_edge = matches[0]
            remaining.remove(segment)
            self.link(negative, "vertex", vertices[1,a])
            self.link(positive, "vertex", vertices[0,b])
            incident[vertices[1,a]].append(negative)
            incident[vertices[0,b]].append(positive)
            self.link(first, "next", 0)
            unused_loops.append(second)
            side_fins = []
            for end in (0,1):
                start, finish = (b,a) if end == 0 else (a,b)
                p, q = positions[end,start], positions[end,finish]
                length = dist(p,q)
                require(length > 1e-9, "Degenerate bearing profile edge")
                sign = 1 if end == 0 else -1
                direction = [sign*(v-u)/length for u,v in zip(p,q)]
                edge = self.new(16, owner=body)
                # The native line uses the original sketch's directed start on
                # both caps, independent of the face winding or chosen fin.
                line = self.new(30, owner=edge, sense="+", pvec=positions[end,origin_edge], direction=direction)
                self.prepend(body, "edge", "previous", "next", edge)
                self.prepend(body, "boundary_curve", "previous", "next", line)
                self.link(edge, "curve", line)
                side = self.new(17, edge=edge, vertex=vertices[end,finish], sense="+" if end == 0 else "-")
                cap_fin = self.new(17, edge=edge, vertex=vertices[end,start], sense="-" if end == 0 else "+", other=side)
                self.link(side, "other", cap_fin)
                self.link(edge, "fin", side if end == 0 else cap_fin)
                incident[vertices[end,finish]].append(side)
                incident[vertices[end,start]].append(cap_fin)
                require(finish not in borders[end], "Forked bearing cap boundary")
                borders[end][finish] = (start, cap_fin)
                side_fins.append(side)
            self.loop(first, [negative,side_fins[1],positive,side_fins[0]])
            # Genuine 115, 123.25 and 135-degree sectors anchor their axial
            # support planes on the moving cut ray; the plane axes stay put.
            surface = self.target(face,"surface")
            if self.graph.nodes[surface].kind == 50:
                x, y, z = self.value(surface,"pvec")
                require(abs(y) < 1e-14 and z < 0 and abs(self.value(surface,"normal")[0]) == 1,
                        "The full bearing axial plane misses its original profile")
                self.put(surface, "pvec", [x, -z*sin(angle), z*cos(angle)])

        shell, front = self.target(walls[0],"shell"), self.target(walls[0],"front_shell")
        for end, phase in enumerate((0.,angle)):
            face = self.new(14, shell=shell, front_shell=front, sense="+" if end else "-")
            surface = self.new(50, owner=face, sense="+", pvec=[0.,0.,0.],
                               normal=[0.,cos(phase),sin(phase)], x_axis=[0.,-sin(phase),cos(phase)])
            self.link(face, "surface", surface)
            self.prepend(body, "boundary_surface", "previous", "next", surface)
            self.prepend(shell, "face", "previous", "next", face)
            self.prepend(front, "front_face", "previous_front", "next_front", face)
            boundary = unused_loops.pop()
            self.link(boundary, "face", face)
            self.link(boundary, "next", 0)
            self.link(face, "loop", boundary)
            start = edge = next(iter(borders[end]))
            fins = []
            while True:
                edge, fin = borders[end][edge]
                fins.append(fin)
                if edge == start:
                    break
                require(len(fins) < 12, "Open bearing cap boundary")
            require(len(fins) == 12, "Incomplete bearing cap profile")
            self.loop(boundary, fins)
        for index in unused_loops:
            del self.graph.nodes[index]
        for vertex, fins in incident.items():
            require(len(fins) == 3, "Invalid bearing boundary incidence")
            self.link(vertex, "fin", fins[0])
            for fin, following in zip(fins, (*fins[1:],0), strict=True):
                self.link(fin, "next_at_vx", following)
        self.put(body, "highest_node_id", self.local_id)


def make_sector(payload, target_degrees, profile, *, expected_current=None):
    require(supports_sector_angle(target_degrees), "Unqualified full bearing sweep")
    primary, _ = split_partition(payload)
    codec = codecs()[1]
    graph = codec["decode"](xt, primary)
    require(graph.encode(xt) == primary, "Unrecognized full bearing graph encoding")
    _Sector(graph, codec).trim(radians(target_degrees), profile)
    apply_caps(graph, target_degrees)
    result = rewrite_rollback(payload, graph.encode(xt), expected_current=expected_current)
    from .native_bearing_revolve_geometry import rewrite_partition
    # Execute the same typed ownership checks used on genuine partial saves.
    rewrite_partition(result, target_degrees, target_degrees)
    return result
