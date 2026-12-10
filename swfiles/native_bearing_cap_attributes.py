# SPDX-License-Identifier: LGPL-2.1-or-later
"""Allocate native face attributes for the two new sector ends of a 608 bearing."""
from math import cos, dist, inf, isfinite, nextafter, radians, sin

from .blind_cut_stock_partition import attribute_payloads
from .native_body_position import require


_FACE = "FACE_ID_2001"
_EPOCH = "SWEntUnchanged"
_COLOR = "SDL/TYSA_COLOUR"
_DOWNSTREAM = "DOWNSTREAM_FACE_ID"
_SECTIONS = {
    1: ((3, 9.65), (3.5, 9.65)), 2: ((3, 5.88), (3.5, 5.88)),
    5: ((-3.5, 4), (3.5, 4)), 7: ((-3.5, 11), (3.5, 11)),
    8: ((3, 5.88), (3, 9.65)), 9: ((3.5, 4), (3.5, 5.88)),
    11: ((3.5, 9.65), (3.5, 11)), 18: ((-3.5, 4), (-3.5, 5.88)),
    19: ((-3.5, 5.88), (-3, 5.88)), 20: ((-3, 5.88), (-3, 9.65)),
    21: ((-3.5, 9.65), (-3, 9.65)), 22: ((-3.5, 9.65), (-3.5, 11)),
}
# SWEntUnchanged uses a signed packed int. Its high word is the body-match
# counter plus an offset specific to the native face role and topology.
# Its low word is the source axis revision.
_WALL_EPOCHS = {
    1: (106, 92), 8: (115, 197), 2: (124, 202), 9: (133, 207),
    5: (142, 212), 18: (151, 217), 19: (160, 222), 20: (169, 227),
    21: (178, 232), 22: (187, 237), 7: (196, 242), 11: (201, 247),
}


def supports_sector_angle(degrees):
    """Finite sweep interval measured against the original 608 sketch and native controls."""
    return isfinite(degrees) and 90 < degrees <= nextafter(285., inf)


def _epoch(match, offset, axis):
    word = ((match + offset) & 65535) << 16 | axis
    return word - (1 << 32) if word >= 1 << 31 else word


def _link(graph, node, field):
    return graph.nodes[graph.value(node, field).target]


def _owned(graph, owner):
    fields = attribute_payloads(graph, owner.identity.target)
    visited, names, previous = set(), set(), 0
    index = graph.value(owner, "attributes_groups").target
    while index:
        node = graph.nodes[index]
        require(node.kind == 81 and index not in visited and _link(graph, node, "owner") is owner
                and graph.value(node, "previous").target == previous, "Broken bearing owner attribute chain")
        visited.add(index)
        definition = _link(graph, node, "definition")
        name = graph.value(_link(graph, definition, "identifier"), "string")
        require(name not in names, "Duplicated bearing face property")
        names.add(name)
        previous, index = index, graph.value(node, "next").target
    require(fields.keys() == names, "Detached native bearing property")
    return fields


def _role(graph, face, angle):
    value = graph.value
    surface = _link(graph, face, "surface")
    loop = _link(graph, face, "loop")
    require(_link(graph, loop, "face") is face and not value(loop, "next").target
            and _link(graph, surface, "owner") is face, "Unrecognized bearing face loop or surface owner")
    first = fin = _link(graph, loop, "fin")
    circles, points, visited = [], [], set()
    while fin.identity.target not in visited:
        visited.add(fin.identity.target)
        require(len(visited) <= 12 and _link(graph, fin, "loop") is loop, "Unexpected bearing face wiring")
        edge = _link(graph, fin, "edge")
        curve = _link(graph, edge, "curve")
        require(_link(graph, curve, "owner") is edge, "Unbound bearing edge support")
        if curve.kind == 31:
            x, y, z = value(curve, "centre")
            require(abs(y) + abs(z) < 1e-12, "A bearing ring moved off the selected axis")
            circles.append((1000*x, 1000*value(curve, "radius")))
        else:
            require(curve.kind == 30, "Unexpected meridian on the sector")
        vertex = _link(graph, fin, "vertex")
        points.append(value(_link(graph, vertex, "point"), "pvec"))
        fin = _link(graph, fin, "forward")
    require(fin is first, "Broken bearing contour")
    if circles:
        require(len(visited) == 4 and len(circles) == 2, "Unexpected inherited bearing face")
        roles = [seg for seg, pair in _SECTIONS.items()
                 if any(all(dist(a, b) < 1e-8 for a, b in zip(sequence, pair, strict=True))
                        for sequence in (circles, reversed(circles)))]
        require(len(roles) == 1, "Unknown bearing profile segment")
        return "side", roles[0]
    require(len(visited) == 12 and surface.kind == 50 and dist(value(surface, "pvec"), (0,0,0)) < 1e-12,
            "Expected one twelve-edge planar end through the axis")
    ends = []
    for end, phase in enumerate((0., angle)):
        normal = (0., cos(phase), sin(phase))
        if (dist(value(surface, "normal"), normal) < 1e-12 and value(face, "sense") == ("+" if end else "-")
                and all(abs(y*normal[1] + z*normal[2]) < 1e-12 and y*sin(phase)-z*cos(phase) > 0
                        for _, y, z in points)):
            ends.append(end)
    require(len(ends) == 1, "Bearing end disagrees with the selected Revolution angle")
    return "cap", ends[0]


def _type_tails(graph, body, needed):
    """Follow the body’s own type directory and verify both links on each attribute."""
    tails, value = {}, graph.value
    directory = _link(graph, body, "attribute_chains")
    require(directory.kind == 70 and value(directory, "list_type") == 4
            and _link(graph, directory, "owner") is body, "Unexpected body attribute directory owner")
    block = _link(graph, directory, "list_block")
    require(block.kind == 74 and not value(block, "next_block").target
            and value(block, "n_entries") == value(directory, "list_length"), "Unexpected attribute directory")
    for entry in value(block, "entries")[:value(block, "n_entries")]:
        node = graph.nodes[entry.target]
        definition = _link(graph, node, "definition")
        name = value(_link(graph, definition, "identifier"), "string")
        if name not in needed:
            continue
        require(name not in tails, "Ambiguous source face attribute definition")
        prev, visited = 0, set()
        while True:
            idx = node.identity.target
            require(node.kind == 81 and idx not in visited and value(node, "previous_of_type").target == prev
                    and _link(graph, node, "definition") is definition, "Broken bearing attribute type chain")
            visited.add(idx)
            nxt = value(node, "next_of_type").target
            if not nxt:
                break
            prev, node = idx, graph.nodes[nxt]
        family = {i for i, n in graph.nodes.items() if n.kind == 81 and value(n, "definition").target == definition.identity.target}
        require(visited == family, "Detached bearing attribute")
        tails[name] = node
    require(tails.keys() == needed, "Missing source face attribute definition")
    return tails


def apply_caps(graph, target_degrees):
    """Mutate an owned working graph after its full-to-sector geometry succeeds."""
    require(graph.schema_name in ("SCH_3000310_30000_13006", "SCH_3501256_35102_13006")
            and supports_sector_angle(target_degrees), "Unqualified bearing cap schema or angle")
    value = graph.value
    body, = (n for n in graph.nodes.values() if n.kind == 12)
    caps, sides = {}, {}
    for face in (n for n in graph.nodes.values() if n.kind == 14):
        kind, identity = _role(graph, face, radians(target_degrees))
        group = sides if kind == "side" else caps
        require(identity not in group, "Duplicate bearing face role")
        group[identity] = face
    require(set(sides) == _SECTIONS.keys() and caps.keys() == {0,1}
            and all(not value(face, "attributes_groups").target for face in caps.values()),
            "Expected twelve attributed walls and two new unassigned caps")

    def values(properties):
        return {name: [value(field, "values") for field in fields]
                for name, fields in properties.items()}

    stores = {role: _owned(graph, face) for role, face in sides.items()}
    by_role = {role: values(fields) for role, fields in stores.items()}
    sample = by_role[1]
    require(sample.keys() in ({_FACE, _EPOCH, _COLOR}, {_FACE, _EPOCH, _DOWNSTREAM}),
            "Unrecognized bearing appearance or provenance")
    stamp = sample[_FACE][0][2]
    axis_epoch = sample[_EPOCH][0][0] & 0xffff
    revisions = set()
    for role, attrs in by_role.items():
        require(attrs.keys() == sample.keys() and attrs[_FACE][0] == [74, 75, stamp, 0, role]
                and len(attrs[_FACE]) == 2 and len(attrs[_FACE][1]) == 2 and attrs[_FACE][1][1] == 0
                and len(attrs[_EPOCH]) == 1 and len(attrs[_EPOCH][0]) == 1
                and (attrs[_EPOCH][0][0] & 0xffff) == axis_epoch
                and all(attrs[key] == sample[key] for key in sample if key not in (_FACE, _EPOCH)),
                "Inconsistent wall producer, appearance or generation")
        revisions.add(attrs[_FACE][1][0])
    body_fields = values(_owned(graph, body))
    require(stamp == 1529948962 and len(revisions) == 12
            and body_fields["LAST_BODY_MODIFYING_FEATURE_ID"] == [[75]], "Unknown bearing producer")
    match, = body_fields["BODY_MATCH"][0]
    require(0 < match < 1 << 31, "Invalid native bearing match counter")
    order = [by_role[role][_FACE][1][0] for role in _WALL_EPOCHS]
    require(order == [9,8,7,6,5,4,3,2,1,10,-1,-2] or
            (0 < order[-1] and order == list(range(order[0], order[0]-12, -1))),
            "Full bearing face revisions no longer correspond to the inherited walls")
    require(max(revisions) < (1 << 31)-2 and len({fields[_EPOCH][0].identity.target for fields in stores.values()}) == 12,
            "Overlapping or exhausted bearing attribute data")
    wall_epochs = []
    for role, fields in stores.items():
        before, after = _WALL_EPOCHS[role]
        row, = fields[_EPOCH]
        require(row.kind == 82 and value(row, "values") == [_epoch(match, before, axis_epoch)],
                "A full bearing wall epoch disagrees with its source body and face")
        wall_epochs.append((row, "values", [_epoch(match, after, axis_epoch)]))
    if _COLOR in sample:
        color, = sample[_COLOR]
        require(len(color) == 3 and all(isfinite(component) and 0 <= component <= 1 for component in color)
                and body_fields.get("SDL/TYSA_COLOUR_2", [color]) == [color], "Ambiguous cap material color")
    else:
        downstream, = sample[_DOWNSTREAM]
        require(len(downstream) == 6 and downstream[0] == 0 and downstream[3:] == [0,0,0]
                and len(body_fields["SDL/TYSA_COLOUR_2"][0]) == 3, "Missing body appearance or downstream provenance")

    tails = _type_tails(graph, body, sample.keys())
    index = max(graph.nodes)
    local_id = value(body, "highest_node_id")
    reference = type(body.identity)
    new_node = type(body)
    additions = {}
    changes = wall_epochs
    def allocate(kind, length, fields):
        nonlocal index
        index += 1
        n = new_node(kind, reference(index), length, fields)
        additions[index] = n
        return n

    for end in (1,0):
        face = caps[end]
        revision = max(revisions) + (1 if end else 2)
        packed_epoch = _epoch(match, 2 if end else 187, axis_epoch)
        payloads = {_EPOCH: ([packed_epoch],), _FACE: (None, None, [40, 75, stamp, 0, end, 0], [revision, 0])}
        if _DOWNSTREAM in sample:
            payloads[_DOWNSTREAM] = (downstream, None, None)
        else:
            payloads[_COLOR] = (color,)
        previous = None
        for key, payload in payloads.items():
            source = tails[key]
            fields = []
            for data in payload:
                fields.append(reference(0) if data is None else allocate(83 if key == _COLOR else 82,
                              len(data), [list(data)]).identity)
            local_id += 1
            new = allocate(81, len(fields), [local_id, value(source, "definition"), face.identity, reference(0),
                           previous.identity if previous else reference(0), reference(0), source.identity, fields])
            changes.append((source, "next_of_type", new.identity))
            tails[key] = new
            changes.append((previous, "next", new.identity) if previous else (face, "attributes_groups", new.identity))
            previous = new
    graph.nodes.update(additions)
    for node, field, desired in changes:
        graph.set_value(node, field, desired)
    graph.set_value(body, "highest_node_id", local_id)
    return tuple(additions)
