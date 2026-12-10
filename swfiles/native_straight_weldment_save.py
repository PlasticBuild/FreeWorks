# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save a measured native single-member weldment with a changed rail length."""

from collections import Counter
from hashlib import sha256
from math import hypot, isclose, isfinite
import re
from struct import pack, pack_into, unpack_from
from zlib import compress, decompressobj

from .native_configured_cut_records import tools
from .native_straight_weldment import HISTORY, MARKER, decode, rail_endpoint, same_member
from .native_supporting_formats.iso_pipe_profile import require
from .native_supporting_formats.iso_tube_geometry import validate_sketch
from .sldtree import read_tree
from .sldtree.archive import read_names


CONFIG = "Contents/Config-0"
HEADER = CONFIG + "-ModelHeader"
LIGHT = CONFIG + "-LWDATA"
PARTITION = CONFIG + "-Partition"
DISPLAY = "Contents/DisplayLists"
CUT_LIST_PROPS = "Contents/CusProps"
CUT_LIST_XML = "docProps/Config-0-Cutlist-Properties.xml"
TOP_FIELDS = {29: "pvec", 30: "pvec", 31: "centre", 50: "pvec", 51: "pvec"}
TOP_COUNTS = {29: 16, 30: 24, 31: 8, 50: 9, 51: 8}
END_PREFIX = pack("<iiiIi", -12345, -12345, -12345, 0, 17000) + bytes(12) + b"\xff" * 4 + bytes(8)
END_SUFFIX = bytes(40) + pack("<d", 1.)
U16_STRING = b"\xff\xfe\xff"
CUT_LENGTH_FIELDS = (b"LENGTH", b"TOTAL LENGTH")
CUT_LENGTH_XML = re.compile(rb'(<CustomProperty Name="(LENGTH|TOTAL LENGTH)" Description="&quot;\2@@@TUBE, '
                            rb'[^"]+" PropertyEditable="TRUE" Type="Text">)([0-9]+\.[0-9]{2})(</CustomProperty>)')


def near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-13)


def occurrences(data, word):
    return tuple(match.start() for match in re.finditer(re.escape(pack("<d", word)), data))


def set_words(data, words):
    result = bytearray(data)
    for offset, before, after in words:
        require(near(unpack_from("<d", data, offset)[0], before), "The native weldment coordinate moved")
        pack_into("<d", result, offset, after)
    return bytes(result)


def edit_history(history, before, after):
    names = read_names(history)
    members = [row for row in names if row.object_id == 31]
    require(len(members) == 1, "Expected exactly one native structural member")
    member = members[0]
    driving, length = rail_endpoint(history, names, member)
    require(near(length, before), "The native rail does not own the starting length")
    mirrors = [at for at in occurrences(history, before)
               if member.offset + 900 < at < member.offset + 1100
               and history[at - len(END_PREFIX):at] == END_PREFIX
               and history[at + 8:at + 8 + len(END_SUFFIX)] == END_SUFFIX]
    require(len(mirrors) == 1, "The structural member does not own the expected rail endpoint")
    return set_words(history, [(at, before, after) for at in (driving, mirrors[0])])


def edit_bounds(data, loc, before, after, section):
    cx, cy, cz, hx, hy, zmax, xmin, ymin, zmin, radius = unpack_from("<10d", data, loc - 40)
    require(cx == cy == zmin == 0 and near(cz, before / 2) and near(zmax, before)
            and near(hx, section.width / 2000) and near(hy, section.height / 2000)
            and hx == -xmin and hy == -ymin and near(radius, hypot(hx, hy, before / 2)),
            "The native weldment bounding box differs from its feature geometry")
    return set_words(data, [(loc - 24, cz, after / 2), (loc, before, after),
                            (loc + 32, radius, hypot(hx, hy, after / 2))])


def edit_partition(payload, xt, codec, before, after):
    first, = unpack_from("<I", payload)
    size, zipped = unpack_from("<II", payload, 20)
    require(payload[4:20] == codec["ZLB_GUID"] and 0 < size < 4 * 1024 * 1024 and first == 32 + zipped
            and payload[first - 4:first + 4] == bytes(8), "Unmeasured native weldment partition framing")
    decoder = decompressobj()
    raw = decoder.decompress(payload[28:28 + zipped], size + 1)
    require(len(raw) == size and decoder.eof and not decoder.unused_data, "Invalid native weldment geometry size")
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw and sum(node.kind == 14 for node in graph.nodes.values()) == 18,
            "Expected the measured native weldment topology")
    changed = Counter()
    for node in graph.nodes.values():
        field = TOP_FIELDS.get(node.kind)
        if field is None:
            continue
        x, y, z = graph.value(node, field)
        if near(z, before):
            graph.set_value(node, field, [x, y, after])
            changed[node.kind] += 1
    require(changed == TOP_COUNTS, "The native tube's upper geometry has unexpected references")
    encoded = graph.encode(xt)
    require(len(encoded) == size, "Editing the upper geometry changed the native graph framing")
    packed = compress(encoded, 9)
    return pack("<I", len(packed) + 32) + payload[4:20] + pack("<II", size, len(packed)) + packed + bytes(4) + payload[first:]


def edit_cut_list(data, xml, before, after):
    """Update the numeric and formatted values of both linked cut-list lengths."""
    old_display, new_display = (f"{value / .0254:.2f}".encode("ascii") for value in (before, after))
    fields = list(CUT_LENGTH_XML.finditer(xml))
    require(tuple(match[2] for match in fields) == CUT_LENGTH_FIELDS
            and all(match[3] == old_display for match in fields),
            "Expected one native cut-list item with measured inch length properties")
    updated_xml = CUT_LENGTH_XML.sub(lambda match: match[1] + new_display + match[4], xml)

    offsets = []
    kinds = Counter()
    names = {f'"{field.decode()}@@@TUBE, '.encode("utf-16-le") for field in CUT_LENGTH_FIELDS}
    for match in re.finditer(re.escape(U16_STRING), data):
        start = match.end() + 1
        for name in names:
            if not data.startswith(name, start):
                continue
            end = start + data[start - 1] * 2
            require(data[end - 2:end] == b'"\x00' and data[end:end + 3] == U16_STRING,
                    "Unmeasured cut-list link string")
            count_at = end + 3
            finish = count_at + 1 + data[count_at] * 2
            value = data[count_at + 1:finish].decode("utf-16-le")
            if value.encode("ascii") == old_display:
                key, new_value = "display", new_display.decode("ascii")
            else:
                require(re.fullmatch(r"[0-9]+\.[0-9]{16}", value) and near(float(value), before),
                        "Unmeasured cut-list length value")
                key, new_value = "meters", f"{after:.16f}"
            offsets.append((count_at, finish, bytes((len(new_value),)) + new_value.encode("utf-16-le")))
            kinds[name, key] += 1
    require(kinds == {(name, field): 1 for name in names for field in ("display", "meters")},
            "Expected matching binary cut-list length properties")
    result = bytearray(data)
    for start, finish, replacement in reversed(offsets):
        result[start:finish] = replacement
    return bytes(result), updated_xml


def edit_archive(original, archive, graph, xt, before, after, section):
    streams = {name: member.expanded for name, member in original.streams.items()}
    require({name for name in streams if re.fullmatch(r"Contents/Config-\d+-Partition", name)} == {PARTITION}
            and streams[HEADER] == streams["Header2"] and len(streams[LIGHT]) == 1437,
            "Expected the measured weldment with one stored configuration")
    changes = {HISTORY: edit_history(streams[HISTORY], before, after)}
    for name in (CONFIG, HEADER, LIGHT):
        locations = occurrences(streams[name], before)
        require(len(locations) == 1 and locations[0] >= 40, "Expected one active tube bounding box")
        changes[name] = edit_bounds(streams[name], locations[0], before, after, section)
    changes["Header2"] = changes[HEADER]
    display = occurrences(streams[DISPLAY], before)
    require(len(display) == 30 and display[:2] == (48, 3715), "Unmeasured native tube display cache")
    changes[DISPLAY] = set_words(streams[DISPLAY], [(at, before, after) for at in display])
    changes[PARTITION] = edit_partition(streams[PARTITION], xt, graph, before, after)
    changes[CUT_LIST_PROPS], changes[CUT_LIST_XML] = edit_cut_list(
        streams[CUT_LIST_PROPS], streams[CUT_LIST_XML], before, after)
    result = archive["rewrite_archive"](original, changes, relocate=True)
    recovered = archive["parse_archive"](result)
    require({name: member.expanded for name, member in recovered.streams.items()} == {**streams, **changes},
            "The rebuilt weldment archive failed exact readback")
    return result


def write(doc, source, staged):
    from .part import exact_bodies
    from .sw2fc import xt

    archive, graph = tools()
    original = archive["read_archive"](source)
    require(sha256(original.data).hexdigest() == doc.Meta.get(MARKER), "The original weldment changed after opening")
    decoded = decode(source, read_tree(str(source)))
    require(decoded is not None, "The native weldment source no longer matches the editable layout")
    length, section, square, label = decoded
    rail, profile, member = (doc.getObject(name) for name in ("MemberPath", "MemberProfile", "StructuralMember"))
    require(all((rail, profile, member)) and set(doc.Objects) == {rail, profile, member}
            and (rail.TypeId, profile.TypeId, member.TypeId) == ("Part::Line", "Sketcher::SketchObject", "Part::Extrusion")
            and (rail.Label, profile.Label, member.Label) == ("3DSketch1", "Sketch1", label),
            "Keep the original weldment path, profile and member")
    require(member.Solid and member.Base == profile and member.DirMode == "Edge"
            and member.DirLink[0] == rail and tuple(member.DirLink[1]) == ("Edge1",)
            and dict(member.ExpressionEngine) == {"LengthFwd": "MemberPath.Z2"}
            and not rail.ExpressionEngine and len(rail.Shape.Vertexes) == 2,
            "The structural member must follow its original straight path")
    validate_sketch(profile, section, square)
    before, after = length / 1000, rail.Z2.Value / 1000
    require(isfinite(after) and after > 0, "The structural member length must be positive")
    result = original.data if near(before, after) else edit_archive(original, archive, graph, xt, before, after, section)
    with staged.open("xb") as output:
        output.write(result)
    observed = decode(staged, read_tree(str(staged)))
    require(observed is not None and near(observed[0] / 1000, after) and observed[1:] == decoded[1:],
            "The native rail and feature tree did not round trip")
    bodies = exact_bodies(str(staged), use_bridge=False)
    require(len(bodies) == 1 and same_member(member.Shape, bodies[0][1]),
            "The saved native solid differs from the edited FreeCAD member")
