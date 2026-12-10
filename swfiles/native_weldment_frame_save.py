# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save driving dimensions and the miter gap of a measured native frame."""

from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from math import hypot, isfinite, sqrt
import re
from struct import pack, pack_into, unpack_from
from zlib import compress, decompressobj

from .native_archive_cache import omit_display
from .native_configured_cut_records import tools
from .native_straight_weldment_save import TOP_FIELDS, near, set_words
from .native_supporting_formats.iso_pipe_profile import require
from .native_supporting_formats.iso_tube_geometry import validate_sketch
from .native_weldment_frame import (
    GROUP_HEADER, HISTORY, MARKER, PATH_CONSTRAINTS, StructuralFrame, corner_options, decode, same_frame,
)
from .native_weldment_geometry import CORNERS
from .native_weldment_miter_gap import shift_gap
from .part_save_version import read_format
from .sldtree import read_tree
from .sldtree.archive import read_names, read_scalars


CONFIG = "Contents/Config-0"
HEADER = CONFIG + "-ModelHeader"
LIGHT = CONFIG + "-LWDATA"
PARTITION = CONFIG + "-Partition"
KEYWORDS = "swXmlContents/KeyWords"
CUTLIST = "docProps/Config-0-Cutlist-Properties.xml"
PROPERTIES = "Contents/CusProps"
WORD = b"\xff\xfe\xff"
CUT_XML = re.compile(rb'(<CustomProperty Name="(LENGTH|TOTAL LENGTH)" Description="&quot;\2@@@TUBE, [^"]+?'
                     rb'&lt;([12])&gt;@[^"]+?" PropertyEditable="TRUE" Type="Text">)([0-9.]+)(</CustomProperty>)')
POINT_COUNTS = {29: 64, 30: 64, 31: 32, 50: 20, 51: 16}
SECTION_OFFSETS = {-0.010, -0.008, -0.006, 0.0, 0.006, 0.008, 0.010}
MITER_FIELDS = {29: "pvec", 32: "centre", 50: "pvec", 51: "pvec"}
MITER_COUNTS = {29: 64, 32: 32, 50: 20, 51: 16}
MITER_OFFSETS = SECTION_OFFSETS | {-.003, .003}
# Each layout has an active coordinate bank and a retained historical carrier.
# The third offset in each dimension bank is its driving value.
HISTORY_LAYOUTS = {
    11000: ((8681, 9005, 9978, 11247, 11271, 11417, 11441, 14616),
            (8851, 9013, 10119, 12548, 12572, 12710, 12734), (5956, 6512)),
    17000: ((9378, 9702, 10752, 12189, 12213, 12359, 12383, 15854),
            (9548, 9710, 10893, 13662, 13686, 13824, 13848), (6605, 7171)),
}
BOUNDS_LAYOUTS = {11000: (2292, 92), 17000: (2418, 160)}


def edit_history(payload, old, new, version):
    width, height, half_width = HISTORY_LAYOUTS[version]
    names = read_names(payload)
    path = [row.offset for row in names if row.object_id == 26]
    member = [row.offset for row in names if row.object_id == 32]
    require(len(path) == len(member) == 1, "Could not isolate the native frame path")
    candidates = [row for row in read_scalars(payload, names)
                  if path[0] < row.offset < member[0] and row.object_id in (27, 28)]
    drivers = {row.object_id: row for row in candidates}
    labels = {row.offset: row.value for row in names}
    require(len(candidates) == 2 and drivers.keys() == {27, 28}
            and [labels.get(drivers[ident].name_offset) for ident in (27, 28)] == ["D1", "D2"]
            and drivers[28].offset - drivers[27].offset == height[2] - width[2],
            "Expected the two native frame driving values")
    shift = drivers[27].offset - width[2]
    require(min(half_width) + shift >= 0 and max(width) + shift + 8 <= len(payload),
            "The native frame geometry moved outside the measured history")
    edits = [(index + shift, old[0], new[0]) for index in width]
    edits.extend((index + shift, old[1], new[1]) for index in height)
    edits.extend((index + shift, old[0] / 2, new[0] / 2) for index in half_width)
    return set_words(payload, edits)


def edit_bounds(payload, offset, old, new):
    def bounds(w, h):
        half = .010
        return (w / 2, h / 2, 0., w + half, h + half, half, -half, -half, -half,
                hypot(w / 2 + half, h / 2 + half, half))

    require(offset >= 0 and offset + 80 <= len(payload)
            and all(near(a, b) for a, b in zip(unpack_from("<10d", payload, offset), bounds(*old), strict=True)),
            "The active frame cache bounds differ from the native geometry")
    data = bytearray(payload)
    pack_into("<10d", data, offset, *bounds(*new))
    return bytes(data)


def miter_line_updates(graph, codec, translate):
    """Use the vertices of the actual edge even when its infinite line starts elsewhere."""
    reference = codec["referenced_node"]
    updates = {}
    for edge in graph.nodes.values():
        if edge.kind != 16:
            continue
        line = reference(graph, edge, "curve", {30, 32})
        if line.kind != 30:
            continue
        first = reference(graph, edge, "fin", {17})
        second = reference(graph, first, "other", {17})
        shifts = []
        for fin in (first, second):
            vertex = reference(graph, fin, "vertex", {18})
            position = graph.value(reference(graph, vertex, "point", {29}), "pvec")
            shifts.append([a - b for a, b in zip(translate(position), position, strict=True)])
        direction = graph.value(line, "direction")
        delta = [a - b for a, b in zip(*shifts, strict=True)]
        parallel = sum(a * b for a, b in zip(delta, direction, strict=True))
        require(all(abs(a - b * parallel) <= 1e-10 for a, b in zip(delta, direction, strict=True)),
                "The edited miter vertices would change the line direction")
        identity = line.identity.target
        require(identity not in updates, "Unexpected shared miter line carrier")
        updates[identity] = [a + b for a, b in zip(graph.value(line, "pvec"), shifts[0], strict=True)]
    require(len(updates) == 128 and sum(node.kind == 30 for node in graph.nodes.values()) == 132,
            "The miter boundary has unrecognized analytic lines")
    return updates


def retarget_boundaries(graph, codec, old, new, frame):
    miter = frame.corner == 1
    fields = MITER_FIELDS if miter else TOP_FIELDS
    expected = MITER_COUNTS if miter else POINT_COUNTS
    gap_step = frame.gap / (1000 * sqrt(2))
    offsets = ({round(base + multiple * gap_step, 8) for base in MITER_OFFSETS
                for multiple in (-1, -.5, 0, .5, 1)} if miter else SECTION_OFFSETS)

    def owned(value, axis):
        delta = value - old[axis]
        if not miter:
            if abs(delta) > .010000000001:
                return False
            require(round(delta, 8) in offsets, "Unexpected native profile coordinate")
            return True
        return round(delta, 8) in offsets

    def translate(point):
        result = point.copy()
        for axis in (0, 1):
            if owned(point[axis], axis):
                result[axis] = (point[axis] + (new[axis] - old[axis]) if miter
                                else point[axis] + new[axis] - old[axis])
        return result

    lines = miter_line_updates(graph, codec, translate) if miter else {}
    counts = [Counter(), Counter()]
    for node in graph.nodes.values():
        field = fields.get(node.kind)
        if field is None:
            continue
        point = graph.value(node, field)
        result = translate(point)
        for axis in (0, 1):
            if owned(point[axis], axis):
                counts[axis][node.kind] += 1
        if result != point:
            graph.set_value(node, field, result)
    require(counts == [expected, expected], "A native frame boundary has unrecognized references")
    for identity, point in lines.items():
        graph.set_value(graph.nodes[identity], "pvec", point)


def dimensions_changed(old, new):
    return any(not near(a, b) for a, b in zip(old, new, strict=True))


def edit_partition(payload, codec, xt, old, new, frame, gap):
    end, = unpack_from("<I", payload)
    size, zipped = unpack_from("<II", payload, 20)
    require(payload[4:20] == codec["ZLB_GUID"] and 0 < size < 4 * 1024 * 1024 and end == 32 + zipped
            and payload[end - 4:end + 4] == bytes(8), "Unexpected native frame partition framing")
    decoder = decompressobj()
    raw = decoder.decompress(payload[28:28 + zipped], size + 1)
    require(len(raw) == size and decoder.eof and not decoder.unused_data, "Invalid native frame geometry size")
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw and sum(node.kind == 14 for node in graph.nodes.values()) == 72,
            "The native partition does not contain the four measured frame solids")
    if dimensions_changed(old, new):
        retarget_boundaries(graph, codec, old, new, frame)
    if not near(frame.gap, gap):
        shift_gap(graph, codec, (gap - frame.gap) / 1000)
    encoded = graph.encode(xt)
    require(len(encoded) == size, "The new frame changed the partition record layout")
    packed = compress(encoded, 9)
    return pack("<I", len(packed) + 32) + payload[4:20] + pack("<II", size, len(packed)) + packed + bytes(4) + payload[end:]


def displayed(meters):
    mm = (Decimal(str(meters)) * 1000).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return format(mm.normalize(), "f").encode("ascii")


def edit_keywords(data, old, new):
    for name, before, after in zip((b"D1", b"D2"), old, new, strict=True):
        prefix = b'<Dimension Name="' + name + b'">'
        source = prefix + displayed(before) + b"</Dimension>"
        require(data.count(source) == 2, "Expected the path and owned frame dimension rows")
        data = data.replace(source, prefix + displayed(after) + b"</Dimension>")
    return data


def cut_metrics(sides):
    return {(field, group): val for group, side in enumerate(sides, 1)
            for field, val in ((b"LENGTH", side), (b"TOTAL LENGTH", 2 * sum(sides)))}


def edit_cut_list(data, xml, old, new):
    prior, updated = cut_metrics(old), cut_metrics(new)
    revised_xml = None
    if xml is not None:
        xml_rows = list(CUT_XML.finditer(xml))
        require(len(xml_rows) == 4 and {(m[2], int(m[3])) for m in xml_rows} == prior.keys()
                and all(m[4] == displayed(prior[m[2], int(m[3])]) for m in xml_rows),
                "Expected two active frame cut-list items with matching length properties")
        revised_xml = CUT_XML.sub(lambda m: m[1] + displayed(updated[m[2], int(m[3])]) + m[5], xml)

    rows = {key: [] for key in prior}
    for match in re.finditer(re.escape(WORD), data):
        first = match.end() + 1
        if first > len(data) or not data.startswith(b'"\x00', first):
            continue
        last = first + data[first - 1] * 2
        if data[last:last + 3] != WORD:
            continue
        name = data[first:last].decode("utf-16-le")
        hit = re.fullmatch(r'"(LENGTH|TOTAL LENGTH)@@@TUBE, .+<([12])>@[^"]+"', name)
        if hit is None:
            continue
        start = last + 3
        finish = start + 1 + data[start] * 2
        key = hit[1].encode("ascii"), int(hit[2])
        rows[key].append((start, finish, data[start + 1:finish].decode("utf-16-le")))
    edits = []
    for key, records in rows.items():
        require(len(records) == 4, "The active and retained cut-list rows are incomplete")
        meters, formatted = records[:2]
        require(re.fullmatch(r"[0-9]+\.[0-9]{16}", meters[2]) and near(float(meters[2]), prior[key])
                and formatted[2].encode("ascii") == displayed(prior[key]),
                "The active frame property values differ from the current dimensions")
        for (start, finish, _), value in ((meters, f"{updated[key]:.16f}"), (formatted, displayed(updated[key]).decode())):
            edits.append((start, finish, bytes((len(value),)) + value.encode("utf-16-le")))
    result = bytearray(data)
    for start, finish, content in sorted(edits, reverse=True):
        result[start:finish] = content
    return bytes(result), revised_xml


def edit_gap(history, old, new):
    at = history.find(GROUP_HEADER)
    require(at >= 58 and history.find(GROUP_HEADER, at + len(GROUP_HEADER)) == -1,
            "Expected one native miter group descriptor")
    corner, recorded = corner_options(history, at - 58)
    require(corner == 1 and near(recorded, old), "The native gap differs from the source group")
    return set_words(history, [(at - 50, old / 1000, new / 1000)])


def replacements(original, codec, xt, old, new, frame, gap, version):
    streams = {name: row.expanded for name, row in original.streams.items()}
    require({name for name in streams if re.fullmatch(r"Contents/Config-\d+-Partition", name)} == {PARTITION}
            and streams[HEADER] == streams["Header2"], "Expected one active frame partition")
    require((CUTLIST in streams) == (version == 17000), "Unexpected native frame cut-list layout")
    projection = sqrt(2)
    adjustment_before = (frame.section.width - projection * frame.gap) / 1000 if frame.corner == 1 else 0.
    adjustment_after = (frame.section.width - projection * gap) / 1000 if frame.corner == 1 else 0.
    cuts_before = tuple(value + adjustment_before for value in old)
    cuts_after = tuple(value + adjustment_after for value in new)
    properties, cutlist = edit_cut_list(streams[PROPERTIES], streams.get(CUTLIST), cuts_before, cuts_after)
    history = streams[HISTORY]
    changes = {
        PARTITION: edit_partition(streams[PARTITION], codec, xt, old, new, frame, gap),
        PROPERTIES: properties,
    }
    if cutlist is not None:
        changes[CUTLIST] = cutlist
    if dimensions_changed(old, new):
        history = edit_history(history, old, new, version)
        config_offset, header_from_end = BOUNDS_LAYOUTS[version]
        header = edit_bounds(streams[HEADER], len(streams[HEADER]) - header_from_end, old, new)
        changes.update({
            CONFIG: edit_bounds(streams[CONFIG], config_offset, old, new),
            HEADER: header,
            "Header2": header,
            LIGHT: edit_bounds(streams[LIGHT], 4, old, new),
            KEYWORDS: edit_keywords(streams[KEYWORDS], old, new),
        })
    if not near(frame.gap, gap):
        history = edit_gap(history, frame.gap, gap)
    changes[HISTORY] = history
    return changes


def editable_frame(doc, frame):
    import FreeCAD as App

    group, member, path, profile = (doc.getObject(name) for name in
                                   ("NativeWeldment", "StructuralFrame", "FramePath", "FrameTubeProfile"))
    require(all((group, member, path, profile)) and len(doc.Objects) == 4 and group.Group == [member]
            and (group.Label, member.Label, path.Label, profile.Label) == (frame.weldment, frame.member, frame.path, frame.profile)
            and isinstance(member.Proxy, StructuralFrame) and member.Profile == profile
            and member.Path[0] == path and tuple(member.Path[1]) == tuple(f"Edge{i}" for i in frame.paths),
            "Keep the original weldment group, member and two sketch links")
    require(all(obj.Placement.Base.Length < 1e-9 and obj.Placement.Rotation.isSame(App.Rotation(), 1e-9)
                for obj in (path, profile, member)), "The edited frame must stay in its original sketch plane")
    require(path.FullyConstrained and path.GeometryCount == 4 and path.ConstraintCount == 11
            and not path.ExpressionEngine and not path.ExternalGeometry, "Keep the original frame constraint graph")
    for index, spec in enumerate(PATH_CONSTRAINTS):
        constraint = path.Constraints[index]
        definition = (constraint.Type, constraint.First)
        if spec[0] == "Coincident":
            definition += (constraint.FirstPos, constraint.Second, constraint.SecondPos)
        require(definition == spec and not constraint.Name, "The original frame relation changed")
    for index, name in ((9, "D1"), (10, "D2")):
        constraint = path.Constraints[index]
        require(constraint.Type == "Distance" and constraint.First == index - 9
                and constraint.Name == name and path.getDriving(index), "Keep both frame dimensions driving")
    validate_sketch(profile, frame.section, True)
    values = tuple(path.getDatum(i).Value / 1000 for i in (9, 10))
    require(all(isfinite(value) and value > 0 for value in values), "The frame dimensions must be positive")
    return member, values


def write(doc, source, target):
    from .part import exact_bodies
    from .sw2fc import xt

    version = read_format(source)
    require(version in HISTORY_LAYOUTS, "Native frame Save As needs a measured SOLIDWORKS 2018 or 2024 record layout")
    archive, codec = tools()
    original = archive["read_archive"](source)
    require(sha256(original.data).hexdigest() == doc.Meta.get(MARKER), "The native frame changed after opening")
    frame = decode(source, read_tree(str(source)))
    require(frame is not None, "The source no longer has the measured frame history")
    require(version != 11000 or frame.corner == 0, "Native SOLIDWORKS 2018 frame Save As requires the measured untreated joints")
    member, new = editable_frame(doc, frame)
    require(getattr(member, "CornerTreatment", "None") == CORNERS[frame.corner]
            and not getattr(member, "CopedCut", False),
            "Native frame Save As preserves the source corner treatment")
    gap = float(getattr(member, "GapWithinGroup", 0))
    require(isfinite(gap) and gap >= 0 and (frame.corner == 1 or gap == 0),
            "A nonnegative gap edit requires a native mitered frame")
    old = frame.width / 1000, frame.height / 1000
    result = original.data
    if dimensions_changed(old, new) or not near(frame.gap, gap):
        updates = replacements(original, codec, xt, old, new, frame, gap, version)
        rewritten = archive["parse_archive"](archive["rewrite_archive"](original, updates, relocate=True))
        expected = {**{name: row.expanded for name, row in original.streams.items()}, **updates}
        require({name: row.expanded for name, row in rewritten.streams.items()} == expected,
                "The native frame archive failed exact readback")
        result = omit_display(archive, rewritten)
    with target.open("xb") as output:
        output.write(result)
    observed = decode(target, read_tree(str(target)))
    require(observed is not None and (observed.weldment, observed.path, observed.profile, observed.member, observed.paths)
            == (frame.weldment, frame.path, frame.profile, frame.member, frame.paths) and observed.section == frame.section
            and observed.corner == frame.corner and near(observed.gap, gap)
            and near(observed.width / 1000, new[0]) and near(observed.height / 1000, new[1]),
            "The edited native frame history failed readback")
    require(same_frame(member.Shape.Solids, exact_bodies(str(target), use_bridge=False)),
            "The four saved frame solids differ from the edited FreeCAD part")
