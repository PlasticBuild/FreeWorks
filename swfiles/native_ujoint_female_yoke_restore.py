# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore the two ear crests when the female yoke slot moves inward."""

from math import copysign

from .native_full_revolve_topology import reference, value, walk
from .native_partial_revolve_geometry import _frame
from .native_patterned_cut_radius_geometry import reader, require, xt
from .native_patterned_cut_topology import assign
from .native_ujoint_female_yoke_geometry import OUTER_RADIUS, SLOT_HALF_WIDTH, _corner, _near, _read_partition
from .native_ujoint_female_yoke_topology import CREST, INITIAL_COUNTS, UPDATED_COUNTS, _counts, _edge_fins, _upper_depth_edits


class _TopologyEdits:
    def __init__(self, graph):
        self.graph = graph
        self.body, = (index for index, node in graph.nodes.items() if node.kind == 12)
        self.next_index = max(graph.nodes) + 1
        self.node_ids = {value(graph, index, "node_id") for index, node in graph.nodes.items()
                         if any(field[0] == "node_id" for field in graph.schemas[node.kind].fields)}
        self.highest = max(value(graph, self.body, "highest_node_id"), *self.node_ids)
        self.node_type = reader()["Node"]
        self.pointer = reader()["Reference"]

    def add(self, kind, preferred_id=None, **fields):
        index = self.next_index
        self.next_index += 1
        values = []
        size = None
        for field, code, count, _ in self.graph.schemas[kind].fields:
            if field == "node_id":
                stored = preferred_id
                if stored is None or stored in self.node_ids:
                    stored = self.highest + 1
                self.node_ids.add(stored)
                self.highest = max(self.highest, stored)
            else:
                stored = fields.pop(field, None if code == "f" else 0)
            if count == "*":
                size = len(stored)
            if code == "p":
                stored = ([self.pointer(item) for item in stored] if isinstance(stored, list)
                          else self.pointer(stored))
            values.append(stored)
        require(not fields, "Unexpected field in the restored crest topology")
        self.graph.nodes[index] = self.node_type(kind, self.pointer(index), size, values)
        return index

    def bind(self, index, **refs):
        for field, target in refs.items():
            assign(self.graph, self.graph.nodes[index], field, target)

    def insert_after(self, prior, added, next_field="next", previous_field="previous"):
        successor = reference(self.graph, prior, next_field)
        self.bind(prior, **{next_field: added})
        self.bind(added, **{previous_field: prior, next_field: successor})
        if successor:
            self.bind(successor, **{previous_field: added})

    def vertex_chain(self, vertex, fins):
        self.bind(vertex, fin=fins[0])
        for fin, following in zip(fins, (*fins[1:], 0), strict=True):
            self.bind(fin, next_at_vx=following)

    def connect_loop(self, fins):
        for i, fin in enumerate(fins):
            self.bind(fin, backward=fins[i - 1], forward=fins[(i + 1) % len(fins)])


def _face(graph, fin):
    return reference(graph, reference(graph, fin, "loop"), "face")


def _end(graph, fin):
    return value(graph, reference(graph, reference(graph, fin, "vertex"), "point"), "pvec")


def _side_arcs(graph, depth):
    circles = {index for index, node in graph.nodes.items()
               if node.kind == 31 and _near(value(graph, index, "centre")[1], depth)
               and _near(value(graph, index, "radius"), OUTER_RADIUS)}
    sides = {}
    for edge, node in graph.nodes.items():
        if node.kind != 16 or reference(graph, edge, "curve") not in circles:
            continue
        fins = _edge_fins(graph, edge)
        floor_fins = [fin for fin in fins if graph.nodes[reference(graph, _face(graph, fin), "surface")].kind == 50]
        require(len(floor_fins) == 1, "The original slot arc does not bound one planar face")
        floor = floor_fins[0]
        wall = next(fin for fin in fins if fin != floor)
        outer = reference(graph, _face(graph, wall), "surface")
        plane = reference(graph, _face(graph, floor), "surface")
        sign = int(copysign(1, _end(graph, floor)[0]))
        wall_point, floor_point = _end(graph, wall), _end(graph, floor)
        require(graph.nodes[outer].kind == 51 and _near(value(graph, outer, "radius"), OUTER_RADIUS)
                and graph.nodes[plane].kind == 50 and _near(abs(value(graph, plane, "normal")[1]), 1)
                and _near(wall_point[0], floor_point[0]) and _near(wall_point[2], -sign * SLOT_HALF_WIDTH)
                and _near(floor_point[2], sign * SLOT_HALF_WIDTH) and sign not in sides,
                "The two remaining arcs do not bound the original slot floor")
        sides[sign] = edge, floor, wall, outer
    require(sides.keys() == {-1, 1}, "Expected both original circular slot-floor arcs")
    return sides


def _ear_surface(graph, outer, sign):
    candidates = []
    for curve, node in graph.nodes.items():
        if node.kind != 38 or value(graph, curve, "sense") != "+":
            continue
        refs = [item.target for item in value(graph, curve, "surface")]
        if outer not in refs:
            continue
        ear, = (item for item in refs if item != outer)
        if graph.nodes[ear].kind == 51 and _near(value(graph, ear, "radius"), 0.009525):
            x, y, _ = value(graph, ear, "pvec")
            if _near(x, sign * OUTER_RADIUS) and _near(y, 0.019685):
                candidates.append((curve, ear))
    require(len(candidates) == 1, "The original crest intersection is missing or ambiguous")
    curve, ear = candidates[0]
    other_faces = [index for index, node in graph.nodes.items()
                   if node.kind == 14 and reference(graph, index, "surface") == ear]
    require(len(other_faces) == 2 and value(graph, other_faces[0], "sense") == value(graph, other_faces[1], "sense"),
            "The surviving ear faces have unexpected orientation")
    return curve, ear, other_faces[0]


def _attribute_crest(edit, face, sibling):
    graph = edit.graph
    previous = 0
    names = set()
    for template in walk(graph, reference(graph, sibling, "attributes_groups"), "next"):
        definition = reference(graph, template, "definition")
        name = value(graph, reference(graph, definition, "identifier"), "string")
        if name not in {"FACE_ID_2001", "DOWNSTREAM_FACE_ID", "SDL/TYSA_COLOUR"}:
            continue
        names.add(name)
        fields = []
        for operand in value(graph, template, "fields"):
            if not operand.target:
                fields.append(0)
                continue
            node = graph.nodes[operand.target]
            require(node.kind in (82, 83), "An original crest attribute has unexpected data")
            fields.append(edit.add(node.kind, values=list(value(graph, operand.target, "values"))))
        attrib = edit.add(81, definition=definition, owner=face, previous=previous, fields=fields)
        if previous:
            edit.bind(previous, next=attrib)
        else:
            edit.bind(face, attributes_groups=attrib)
        edit.insert_after(template, attrib, "next_of_type", "previous_of_type")
        previous = attrib
    require({"FACE_ID_2001", "DOWNSTREAM_FACE_ID"} <= names, "The crest lost its original feature attribution")


def _restore_side(edit, sign, arc, depth):
    graph = edit.graph
    edge, floor, wall, outer = arc
    curve, ear, sibling = _ear_surface(graph, outer, sign)
    floor_loop, outer_loop = (reference(graph, fin, "loop") for fin in (floor, wall))
    shell, exterior = (reference(graph, sibling, field) for field in ("shell", "front_shell"))
    face_id, loop_id = (469, 226) if sign < 0 else (436, 434)
    face = edit.add(14, face_id, shell=shell, front_shell=exterior, surface=ear, sense=value(graph, sibling, "sense"))
    loop = edit.add(15, loop_id, face=face)
    edit.bind(face, loop=loop)
    edit.insert_after(sibling, face)
    edit.insert_after(sibling, face, "next_front", "previous_front")
    edit.insert_after(sibling, face, "next_on_surface", "previous_on_surface")
    _attribute_crest(edit, face, sibling)

    x, z = _corner(depth)
    first_point = edit.add(29, pvec=[sign * x, depth, -sign * z])
    second_point = edit.add(29, pvec=[sign * x, depth, sign * z])
    first = edit.add(18, point=first_point, owner=edit.body)
    second = edit.add(18, point=second_point, owner=edit.body)
    old_end = reference(graph, floor, "vertex")
    old_start = reference(graph, wall, "vertex")
    for vertex, point, after_vertex in ((first, first_point, old_start), (second, second_point, old_end)):
        edit.bind(point, owner=vertex)
        edit.insert_after(after_vertex, vertex)
        edit.insert_after(reference(graph, after_vertex, "point"), point)

    circle = reference(graph, edge, "curve")
    extension = edit.add(16, owner=edit.body, curve=circle)
    crest = edit.add(16, owner=edit.body, curve=curve)
    line_curve = edit.add(30, sense="-", pvec=[sign * x, depth, value(graph, ear, "pvec")[2]],
                          direction=[0.0, 0.0, -1.0])
    line = edit.add(16, owner=edit.body, curve=line_curve)
    edit.bind(line_curve, owner=line)
    edit.insert_after(circle, line_curve)
    for prior, added in ((edge, extension), (extension, crest), (crest, line)):
        edit.insert_after(prior, added)
    edit.insert_after(edge, extension, "next_on_curve", "previous_on_curve")
    edit.insert_after(reference(graph, curve, "owner"), crest, "next_on_curve", "previous_on_curve")

    # The floor wraps first around one outer arc, then along the straight
    # crest edge, then along the opposite arc. The outer wall closes the
    # other side with the existing cylinder-cylinder intersection.
    sense, opposite = ("+", "-") if sign > 0 else ("-", "+")
    floor_line = edit.add(17, loop=floor_loop, vertex=second, edge=line, sense=sense)
    inner_line = edit.add(17, loop=loop, vertex=first, edge=line, sense=opposite, other=floor_line)
    outer_crest = edit.add(17, loop=outer_loop, vertex=first, edge=crest, sense=sense)
    inner_crest = edit.add(17, loop=loop, vertex=second, edge=crest, sense=opposite, other=outer_crest)
    floor_arc = edit.add(17, loop=floor_loop, vertex=old_end, edge=extension, sense=value(graph, floor, "sense"))
    outer_arc = edit.add(17, loop=outer_loop, vertex=second, edge=extension,
                         sense=value(graph, wall, "sense"), other=floor_arc)
    edit.bind(floor_line, other=inner_line)
    edit.bind(outer_crest, other=inner_crest)
    edit.bind(floor_arc, other=outer_arc)
    edit.bind(loop, fin=inner_line)
    edit.bind(line, fin=floor_line if sense == "+" else inner_line)
    edit.bind(crest, fin=outer_crest if sense == "+" else inner_crest)
    edit.bind(extension, fin=floor_arc)
    edit.connect_loop([inner_line, inner_crest])

    old_fins = list(walk(graph, reference(graph, old_end, "fin"), "next_at_vx"))
    require(floor in old_fins, "The original slot fin is missing from its vertex chain")
    old_fins[old_fins.index(floor)] = floor_arc
    edit.vertex_chain(old_end, old_fins)
    edit.bind(floor, vertex=first)
    edit.vertex_chain(first, [floor, inner_line, outer_crest])
    edit.vertex_chain(second, [floor_line, outer_arc, inner_crest])

    next_floor = reference(graph, floor, "forward")
    edit.bind(floor, forward=floor_line)
    edit.bind(floor_line, backward=floor, forward=floor_arc)
    edit.bind(floor_arc, backward=floor_line, forward=next_floor)
    edit.bind(next_floor, backward=floor_arc)
    prev_outer = reference(graph, wall, "backward")
    edit.bind(prev_outer, forward=outer_arc)
    edit.bind(outer_arc, backward=prev_outer, forward=outer_crest)
    edit.bind(outer_crest, backward=outer_arc, forward=wall)
    edit.bind(wall, backward=outer_crest)


def restore_crests(payload, before, after):
    """Split each floor arc and reconnect the crest surfaces using the source's analytic supports."""
    require(before > CREST > after, "Expected an inward depth edit across the two ear crests")
    _, split, graph, _ = _read_partition(payload, face_count=18)
    require(_counts(graph) == UPDATED_COUNTS, "Unexpected source topology above the female-yoke crests")
    sides = _side_arcs(graph, before)
    for (index, field), changed in _upper_depth_edits(graph, before, after).items():
        graph.set_value(graph.nodes[index], field, changed)
    edit = _TopologyEdits(graph)
    for sign, arc in sorted(sides.items()):
        _restore_side(edit, sign, arc, after)
    graph.set_value(graph.nodes[edit.body], "highest_node_id", edit.highest)
    require(_counts(graph) == INITIAL_COUNTS, "The restored crests have unexpected incidence counts")
    raw = graph.encode(xt)
    require(reader()["decode"](xt, raw).encode(xt) == raw, "The restored crest partition did not pass readback")
    return _frame(raw) + payload[split:]
