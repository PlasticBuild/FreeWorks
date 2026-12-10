# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve a 2024 obround's face-mounted circular sketch and its diameter driver."""
from math import dist, isclose, isfinite
from struct import pack, unpack_from
from xml.etree.ElementTree import ParseError, fromstring

from ..native_body_position import KEYWORDS, PARTITION, require
from ..native_counterbore_pmi import PMI, caption_offset
from .archive import read_classes, read_names, read_scalars
from .raw_array_sketches import _point, _record_heads, _segment, _tables


def _declaration(name):
    value = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(value)) + value


def _class(data, name):
    declaration = _declaration(name)
    require(data.count(declaration) == 1, "Missing or repeated native " + name)
    return data.index(declaration)


def _face_owner(owned, pad_height, class_shift=0, *, cap_origin=(0,0)):
    face = _class(owned, "moFaceRefPlnData_c")
    require(_class(owned, "moCompFace_c") == face + 169
            and _class(owned, "moICE_c") == face + 759,
            "The circular sketch has an unrecognized face attachment")
    require(unpack_from("<6d", owned, face+24) == (0,0,pad_height,0,0,1)
            and dist(unpack_from("<2d",owned,face+533), cap_origin) < 2e-14
            and unpack_from("<4d",owned,face+549) == (pad_height,0,0,1),
            "The attached sketch and its saved top plane disagree")
    for at in (89, 678):
        require(unpack_from("<2d", owned, face + at) == (-pad_height, 1),
                "The sketch transform does not invert its top face")
    # One EndFace selector plus the four outer segments of the capsule.
    # The central through-circle never appears in this outer wire.
    stamps = set()
    for at, cls, segment in ((313, 0x8104, 1), (337, 0x80fb, 4), (357, 0x80fb, 1),
                              (377, 0x80fb, 2), (397, 0x80fb, 3)):
        tag, empty, producer, scope, owner, stamp, edge = unpack_from("<4H3I", owned, face + at)
        require((tag, empty, producer, scope, owner, edge) == (cls+class_shift, 0, 0x80fd+class_shift, 0x100+class_shift, 35, segment)
                and stamp > 0, "The native selected face is not the Pad's end cap")
        stamps.add(stamp)
    require(len(stamps) == 1, "The native face selector combines different parent generations")
    return stamps.pop()


def cut_timestamp(data, class_shift=0):
    """Read the generation shared by the Cut floor and its sketch-segment wall."""
    stamps = set()
    for name, role in (("moEndFace3IntSurfIdRep_c", 1), ("moFromSktEnt3IntSurfIdRep_c", 6)):
        at = _class(data, name) + len(_declaration(name))
        pad, ref, scope, owner, stamp, selector = unpack_from("<3H3I", data, at)
        require((pad, ref, scope, owner, selector) == (0, 0x80fd+class_shift, 0x100+class_shift, 44, role) and stamp > 0,
                "The floor or wall is not owned by the native circular Pocket")
        stamps.add(stamp)
    require(len(stamps) == 1, "The two circular Pocket selectors have different generations")
    return stamps.pop()


def _circle(owned, sketch):
    tables = _tables(owned, _record_heads(owned))
    require(len(tables) == 2 and [(len(rows), is_points) for _, rows, is_points in tables] ==
            [(2, True), (1, False)], "Expected one circular sketch segment and its two original points")
    points = [_point(owned, row) for row in tables[0][1]]
    require(None not in points, "Unknown circle point encoding")
    circle = _segment(owned, tables[1][1][0], points)
    public = sketch["segments"]
    require(circle and circle.get("kind") == "arc" and circle.get("full_circle") and len(public) == 1
            and not circle["construction"] and circle["direction"] == 1 and not sketch.get("relations")
            and all(circle[k] == public[0].get(k) for k in circle), "The diameter lost its original circle")
    return public[0]


def sketch_radius_m(history):
    """Return the actual geometric radius from the original sketch's center and construction rim."""
    names=read_names(history)
    owners=[r for r in names if r.object_id is not None]
    count=6 if owners[-1].object_id==52 else 5
    features=owners[-count:]
    require([r.object_id for r in features]==[26,35,36,44,51,52][:count],
            "The curved Pocket pattern has a different native feature sequence")
    profile,cut=features[2:4]
    section=history[profile.offset:cut.offset]
    tables=_tables(section,_record_heads(section))
    require([(len(records),points) for _,records,points in tables]==[(2,True),(1,False)],
            "The circular sketch must contain exactly one arc and its two stored points")
    arc=tables[1][1][0]
    require(unpack_from("<HH",section,arc+64)==(1,1) and unpack_from("<H",section,arc+84)==(0,),
            "The circle no longer uses its original center and rim")
    center,rim=[unpack_from("<2d",section,at+66) for at in tables[0][1]]
    radius=dist(center,rim)
    params=[d for d in read_scalars(history,names,sw_version=17000)
            if profile.offset<d.name_offset<cut.offset and not d.retired]
    require(len(params)==1 and params[0].object_id==37 and dist(center,(.003,.002125))<2e-14
            and radius>0 and isclose(2*radius,params[0].value,rel_tol=0,abs_tol=2e-14),
            "The circle's stored radius and driving diameter disagree")
    return radius


def _geometry(partition, pad, generation, center, radius, floor_z, cut_generation, *, cap_origin=(0,0)):
    from ..native_corner_pattern_pitch_geometry import _decoded
    from ..native_full_revolve_topology import attributes, reference
    graph, _, _ = _decoded(partition)
    found = set()
    for idx, node in graph.nodes.items():
        if node.kind != 14:
            continue
        attrs = attributes(graph, idx).get("FACE_ID_2001", [])
        if len(attrs) != 2:
            raise ValueError("The circular Pocket shape has an unrecognized face owner")
        path = attrs[0]
        surface = graph.nodes[reference(graph, idx, "surface")]
        require(reference(graph, surface.identity.target, "owner") == idx, "Unexpected surface owner")
        if path == [40, 35, generation, 0, 1, 0]:
            require(surface.kind == 50 and graph.value(surface, "normal") == [0, 0, 1]
                    and dist(graph.value(surface, "pvec"), (*cap_origin,pad)) < 2e-14, "The original Pad cap changed")
            role = "cap"
        elif path == [81, 44, cut_generation, 0, 1, 0, 0]:
            require(surface.kind == 50 and graph.value(surface, "normal") == [0, 0, 1]
                    and all(isclose(a, b, abs_tol=2e-14, rel_tol=0) for a,b in
                            zip(graph.value(surface, "pvec"), (*center, floor_z))),
                    "The stored Pocket floor moved away from the dimensioned sketch")
            role = "floor"
        elif path == [83, 44, cut_generation, 0, 6, -1, 0]:
            require(surface.kind == 51 and
                    min(dist(graph.value(surface, "axis"), axis) for axis in ((0,0,1),(0,0,-1))) < 2e-14
                    and isclose(graph.value(surface, "radius"), radius, abs_tol=2e-14, rel_tol=0)
                    and all(isclose(a, b, abs_tol=2e-14, rel_tol=0)
                            for a,b in zip(graph.value(surface, "pvec")[:2], center)),
                    "The actual Pocket wall disagrees with its sketch circle")
            role = "wall"
        else:
            continue
        require(role not in found, "Repeated native top, floor or circular wall")
        found.add(role)
    require(found == {"cap", "floor", "wall"}, "Missing the original cap, pocket floor or wall")


def annotate(tree, data, names, scalars, streams):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    tail = tuple(f.get("type") for f in features[4:])
    if ([f.get("type") for f in features[:4]] != ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut"]
            or tail not in ((), ("LPattern",), ("LPattern", "MirrorPattern"))
            or tree.get("errors") or len(features[0].get("sketch", {}).get("segments", [])) != 5):
        return False
    native = [n for n in names if n.object_id is not None]
    rows = native[-len(features):]
    if ([r.object_id for r in rows] != [26, 35, 36, 44, 51, 52][:len(features)]
            or [r.value for r in rows] != [f["name"] for f in features]):
        return False
    stock, pad, profile, cut = features[:4]
    lower, upper = rows[2].offset, rows[3].offset
    end = rows[4].offset if tail else len(data)
    shift = 4*len(tail)
    try:
        require(pad["parents"] == [stock["name"]] and cut["parents"] == [profile["name"]]
                and profile["parents"] in ([], [pad["name"]]) and not any(f.get("suppressed") for f in features)
                and all(f.get("end") == "blind" and not f.get("reverse") and not f.get("both_directions")
                        for f in (pad,cut)), "Expected the original attached blind Pocket")
        height = pad["depth"] / 1000
        owned = data[lower:upper]
        from .obround_outline import stock_outline
        cap_origin = stock_outline(data[rows[0].offset:rows[1].offset])[5] if tail else (0,0)
        stamp = _face_owner(owned, height, shift, cap_origin=cap_origin)
        sketch = profile["sketch"]
        require(sketch["to_model"]["origin"] == [0, 0, pad["depth"]]
                and sketch["to_model"]["rotation"] == [1,0,0,0,1,0,0,0,1]
                and sketch["to_model"]["scale"] == 1, "The attached sketch has another orientation")
        circle = _circle(owned, sketch)
        active = [s for s in scalars if lower < s.name_offset < upper and not s.retired]
        require(len(active) == 1 and active[0].object_id == 37, "Missing the lone circular Pocket driver")
        row, = active
        require(data[row.name_offset-10:row.name_offset] == pack("<HHIH", 1, 0x80cc+shift, 0, 0x80ce+shift)
                and data.startswith(pack("<BBIiiHHiiH", 0, 0, 15, 2, 0, 0x80c3+shift, 0, -1, 0, 0x80d2+shift)
                                    + bytes.fromhex("7f77feffffffffffffff"), row.offset+29),
                "The diameter does not refer to the original arc slot zero")
        driver_name, = [n.value for n in names if n.offset == row.name_offset]
        require(len(sketch["dimensions"]) == 1, "Unrecognized circular Pocket parameter list")
        dim, = sketch["dimensions"]
        require(dim["name"] == driver_name + "@" + profile["name"] and dim["system_value"] == row.value
                and isfinite(row.value) and isclose(row.value*1000, circle["radius"]*2, abs_tol=1e-10),
                "The saved circle and its driving dimension disagree")
        pmi = streams[PMI]
        index = streams[KEYWORDS]
        title = fromstring(index[index.index(b"<?xml "):]).get("Name")
        require(isinstance(title, str) and title, "The file has no local native model name")
        local = b"<objID=13>"
        qualified = local + b"<config Name=Default,ID=0><component Name=" + title.encode() + b".SLDPRT>"
        pmi_offset = caption_offset(pmi, dim["name"].encode(), b"<MOD-DIAM><DIM>", b"Diameter",
                                    object_id=13, reference_owner=local, qualified_owner=qualified)
        require(unpack_from(">d", pmi, pmi_offset)[0] == row.value, "The Pocket's semantic diameter differs")
        _geometry(streams[PARTITION], height, stamp, tuple(v/1000 for v in circle["center"][:2]),
                  circle["radius"]/1000, height-cut["depth"]/1000, cut_timestamp(data[upper:end], shift),
                  cap_origin=cap_origin)
    except (IndexError, KeyError, TypeError, ValueError, ParseError):
        return False
    profile["parents"] = [pad["name"]]
    sketch["native_pad_top_support"] = pad["name"]
    sketch["native_circle_drivers"] = [(driver_name, circle["index"], "Diameter", row.value*1000)]
    dim["driving"] = True
    return True

