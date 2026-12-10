# SPDX-License-Identifier: LGPL-2.1-or-later
"""Offline fixed-topology edit of a measured SOLIDWORKS cylinder Shell."""

from dataclasses import dataclass
from functools import lru_cache
from math import isfinite, pi, sin
from pathlib import Path
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from
from zlib import compress, decompressobj

from .native_counterbore_pmi import caption_offset
from .native_named_configuration_records import XML_PART, config_records, cylinder_parameters
from .sldtree import cylinder_shell as shell
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.keywords import read_history
from .sldtree.normalize import _kind
from .sw2fc import partition, xt


TRIAL = Path(__file__).resolve().with_name("native_trial")
PMI = "Contents/PMISemanticDataDB"
KEYWORDS = "swXmlContents/KeyWords"
CONFIG = "Contents/Config-0"
DISPLAY = "Contents/DisplayLists"
DISPLAY_CURRENT = "_DL_VERSION_17000/DLUpdateStamp"
DISPLAY_OMITTED = "_DL_VERSION_-17000/DLUpdateStamp"
HEIGHT = .015
RADIUS = .010
ROLLBACK_SIZE = {5878: 3243, 6266: 3365, 6654: 3397, 7042: 3429}
ROLLBACK_BINDINGS = ((0x102, 0x12f, 0x9f, 0xa1), (0xde, 0x10b, 0x9e, 0xa0))
MARK = re.compile(rb'(<Feature id="35" Name="Shell1" Type="Shell"><Dimension Name="D1">)([0-9.]+)(</Dimension></Feature>)')


@dataclass(frozen=True)
class ShellSource:
    thickness_mm: float
    selector_point_mm: tuple[float, float, float]
    pad_id: int
    shell_id: int
    pad_stamp: int
    world_mark: int
    source_binding_id: int
    face_serial: int
    inherited_clock: tuple[int, int]
    display_present: bool


@lru_cache(maxsize=1)
def codecs():
    return (run_path(str(TRIAL / "standalone-feature-writer.py")),
            run_path(str(TRIAL / "parasolid-13006-graph.py")))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def expanded(archive):
    return {name: member.expanded for name, member in archive.streams.items()}


def frame(data, inflated):
    require(len(data) >= 36, "Expected a complete Parasolid frame")
    length, guid, size, packed = unpack_from("<I16sII", data)
    frame_end = length + 4
    require(guid == partition.GUID and size == inflated and frame_end == packed + 36 <= len(data)
            and data[frame_end - 8:frame_end] == bytes(8), "Unexpected Parasolid frame structure")
    decoder = decompressobj()
    body = decoder.decompress(data[28:28 + packed], size + 1)
    require(len(body) == size and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail,
            "Malformed Parasolid transmit")
    return body, frame_end


def framed(body):
    compressed = compress(body, 9)
    return pack("<I16sII", len(compressed) + 32, partition.GUID, len(body), len(compressed)) + compressed + bytes(8)


def kernel_fields(thickness, cavity=(84, 88, 49, 66, (6,), (70,))):
    """Analytic inner-rim radius and measured end-plane precision."""
    wall, bottom, lower, upper, floor_trims, rim_trims = cavity
    inside = RADIUS - thickness
    floor = HEIGHT - (HEIGHT - thickness)
    result = {lower: ("CIRCLE", {"centre": [0., 0., floor], "radius": inside}),
              upper: ("CIRCLE", {"radius": inside}), wall: ("CYLINDER", {"radius": inside}),
              bottom: ("PLANE", {"pvec": [0., 0., thickness]})}
    for trims, z in ((floor_trims, floor), (rim_trims, HEIGHT)):
        for trim in trims:
            point = [inside, 0., z]
            result[trim] = ("TRIMMED_CURVE", {"point_1": point, "point_2": point})
    return result


def history_fields(thickness):
    inside = RADIUS - thickness
    floor = HEIGHT - (HEIGHT - thickness)
    return {1250: thickness, 1305: -inside, 1313: inside * sin(pi),
            1639: floor, 1663: floor, 1809: floor, 1833: thickness}


def display_state(data):
    present = DISPLAY in data
    current = DISPLAY_CURRENT in data
    active = DISPLAY_CURRENT if current else DISPLAY_OMITTED
    alternate = DISPLAY_OMITTED if current else DISPLAY_CURRENT
    stamp = data.get(active, b"")
    lightweight = data.get(CONFIG + "-LWDATA", b"")
    model = data.get("ModelStamps", b"")
    require(len(stamp) == 6 and stamp[4:] == bytes(2) and alternate not in data
            and len(lightweight) == 1437 and len(model) == 12 and lightweight[:4] == model[4:8]
            and (not present or current) and (not current or stamp[:4] == lightweight[:4]),
            "Unmeasured Shell display-cache state")
    return present


def omit_stale_display(source):
    """Evict the obsolete display cache while retaining the native save preference."""
    helper, _ = codecs()
    parse = helper["parse_archive"]
    original = parse(source)
    if not display_state(expanded(original)):
        return source
    members = list(original.streams.values())
    display = original.streams[DISPLAY]
    index = members.index(display)
    require(0 < index < len(members) - 1 and original.central_entries_end < original.footer
            and members == sorted(members, key=lambda member: member.local), "Unmeasured Shell display directory")
    central_end = members[index + 1].central
    name_size = len(DISPLAY)
    require(unpack_from("<HHH", source, display.central + 28) == (name_size, 0, 0)
            and unpack_from("<HH", source, display.local + 26) == (name_size, 0)
            and central_end == display.central + 46 + name_size, "Unmeasured Shell display member framing")
    encoded_name = source[display.central + 46:central_end]
    require(encoded_name == source[display.local + 30:display.payload]
            and all(label not in member.expanded for member in members if member is not display
                    for label in (b"DisplayLists", "DisplayLists".encode("utf-16-le"))),
            "Another Shell stream still refers to the display cache")
    count = len(members)
    require(unpack_from("<HHIIH", source, original.footer + 8) == (
        count, count, original.footer - original.central, original.central - helper["OFFSET_BIAS"], 0),
        "Unmeasured Shell display directory footer")

    result = bytearray(source)
    result[display.local:display.end] = bytes(display.end - display.local)
    result[display.central:original.central_entries_end] = (
        source[central_end:original.central_entries_end] + bytes(central_end - display.central))
    pack_into("<HH", result, original.footer + 8, count - 1, count - 1)
    result = bytes(result)
    recovered = parse(result)
    kept = {member.name: member for member in members if member is not display}
    require(tuple(recovered.streams) == tuple(kept)
            and not display_state(expanded(recovered)), "Shell display omission did not reopen")
    for name, old in kept.items():
        entry = recovered.streams[name]
        size = 46 + sum(unpack_from("<HHH", source, old.central + 28))
        require((entry.local, entry.payload, entry.end, entry.expanded) == (old.local, old.payload, old.end, old.expanded)
                and result[entry.local:entry.end] == source[old.local:old.end]
                and result[entry.central:entry.central + size] == source[old.central:old.central + size],
                f"Shell display omission changed {name}")
    return result


def selector(data):
    configs, active, models, files = config_records(data, XML_PART, "PART", expected_slots=(0,))
    require(active == 0 and configs[0][0] == "Default" and len(models) == len(files) == 1
            and data["Contents/CnfgObjs"] == b"\0" * 4 + b"\xff\xfe\xff\0" * 2
            and sum(name.endswith("ResolvedFeatures") for name in data) == 1
            and "_MO_VERSION_17000/History" in data, "The measured single configuration changed")
    errors = []
    raw = read_history(data, errors)
    modeling = [(kind, row["name"], row["source_id"], row.get("suppressed", False)) for row in raw
                if (kind := _kind(row, {})) not in (None, "plane")]
    require(not errors and sorted(modeling) == [("extrude", "Boss-Extrude1", 33, False),
                                                ("shell", "Shell1", 35, False), ("sketch", "Sketch1", 26, False)],
            "Expected the one measured Sketch/Pad/Shell feature stack")
    history = data[shell.HISTORY]
    cylinder = cylinder_parameters(history)
    require((cylinder["radius_mm"], cylinder["pad_mm"]) == (10, 15), "The measured upstream cylinder dimensions changed")
    classes = read_classes(history)
    location = shell._class(classes, "moShell_c")
    comp = shell._class(classes, "moCompFace_c")
    chooser = shell._class(classes, "moPerBodyChooserData_c")
    names = read_names(history)
    require(len(history) - location == 2619 and shell._record(names, "Shell1", 35).offset == location + 15
            and shell._record(names, "Boss-Extrude1", 33).offset < chooser < location,
            "The measured bounds of the Shell record changed")
    owner, = [value for value in read_scalars(history, names) if value.object_id == 34]
    require(owner.offset == location + 1250 and any(name.offset == owner.name_offset and name.value == "D1" for name in names),
            "The named Shell thickness does not resolve")
    thickness = owner.value
    require(isfinite(thickness) and .002 <= thickness <= .0025, "Use the measured 2.0 to 2.5 mm interval")
    require(history[location + 1321:location + 1329] == pack("<d", HEIGHT), "The native Shell endpoint is not on the upper rim")
    values = history_fields(thickness)
    require(all(history[location + offset:location + offset + 8] == pack("<d", value)
                for offset, value in values.items()), "The measured Shell RF fields disagree")
    stamp = shell._selector(history, location, comp, chooser, 33)
    require(shell._bound_cap(data[shell.PARTITION], 33, stamp, 35, thickness) == [0, 0, 15],
            "The active body cannot resolve the original Pad cap")
    return location, thickness, stamp


def downstream_clock(graph, face):
    clocks = []
    for attr in graph.nodes.values():
        if attr.name != "ATTRIBUTE" or attr["owner"] != face:
            continue
        definition = graph.nodes[attr["definition"]]
        if graph.nodes[definition["identifier"]]["string"] == "DOWNSTREAM_FACE_ID":
            refs = [entry for entry in attr["fields"] if entry]
            require(len(refs) == 1, "Unmeasured downstream record")
            values = graph.nodes[refs[0]]["values"]
            require(len(values) == 6 and values[0] == 0 and values[3:] == [0] * 3,
                    "Invalid downstream clock operands")
            clocks.append(tuple(values[1:3]))
    require(len(clocks) == 1, "No unique downstream clock")
    return clocks[0]


def epoch(graph, rollback, history, config, at):
    """Check observable source-state joins without changing their meanings."""
    marks = (unpack_from(">I", rollback, 0x6a)[0], unpack_from(">I", rollback, 0x8c)[0])
    owner = unpack_from("<I", history, at + 244)[0]
    serial = unpack_from("<I", history, at + 432)[0]
    require(0 < owner < 65534 and serial == owner + 2, "The compact Shell selectors have an invalid source serial")
    matches = [(binding, face) for binding, face, binding_tag, face_tag in ROLLBACK_BINDINGS
               if rollback.startswith(pack(">IHI", 1, binding_tag, owner), binding - 6)
               and rollback.startswith(pack(">IHH", 1, face_tag, serial), face - 6)]
    require(len(matches) == 1, "Expected one authenticated compact rollback binding and face serial")
    clock = unpack_from(">ii", rollback, 0x815)
    world = graph.nodes[1]
    require(world.name == "WORLD" and marks[0] == marks[1] == world["highest_id"] == world["current_id"]
            == unpack_from("<I", history, at + 240)[0], "The rollback and active WORLD marks disagree")
    require(len(config) == 25026 and all(unpack_from("<I", source, offset)[0] == owner
                                       for source, offset in ((history, at + 244), (history, at + 252),
                                                              (config, 2984), (config, 2992))),
            "The rollback ID does not match the native configuration binding")
    require(clock == downstream_clock(graph, 50) == downstream_clock(graph, 82),
            "The pre-Shell downstream clocks disagree")
    return marks[0], owner, serial, clock


def ordinary_epoch(graph, rollback, history, config, at, saves, pad_faces):
    """Join the active body and added Save3 journal to the original Pad rollback."""
    world = shell.node(graph, 1, "WORLD")
    current, pending, reserved, stable = unpack_from("<4I", history, at + 240)
    serial = unpack_from("<I", history, at + 432)[0]
    high = world["highest_id"]
    growth = len(rollback) - 3243
    require(0 < current == world["current_id"] == high - saves and 0 < stable < pending < serial
            and len(config) == 25026 and (pending, reserved, stable) == unpack_from("<3I", config, 2984)
            and reserved == 1 and (high, current) == (unpack_from(">I", rollback, 106)[0],
                                                     unpack_from(">I", rollback, 140)[0])
            and rollback[2934 + growth] == current - 3, "The ordinary-save snapshot and active WORLD disagree")
    matches = [binding for binding, face, _, _ in ROLLBACK_BINDINGS
               if unpack_from(">I", rollback, binding)[0] == stable and unpack_from(">H", rollback, face)[0] == stable + 2
               and rollback[binding - 10:binding - 2] == bytes.fromhex("000052ff00000001")
               and rollback[binding + 4:binding + 10] == bytes.fromhex("005100000001")
               and rollback[face - 8:face - 2] == bytes.fromhex("005200000001")]
    require(len(matches) == 1, "The ordinary-save rollback has no unique stable Pad owner")
    clock = unpack_from(">ii", rollback, 2069 + growth)
    require(all(downstream_clock(graph, face) == clock for face in pad_faces), "The Pad producer clocks disagree")
    return current, stable, serial, clock


def _trim_chain(graph, body):
    visited = set()
    prior, current = 0, body["curve"]
    while current:
        require(current not in visited, "The Shell body trim chain contains a cycle")
        trim = shell.node(graph, current, "TRIMMED_CURVE")
        require(trim["owner"] == body.index and trim["previous"] == prior, "The Shell body trim chain is broken")
        visited.add(current)
        prior, current = current, trim["next"]
    return visited


def _circle_aliases(graph, circle, body, count):
    owners, trims = set(), set()
    point = [circle["radius"], 0., circle["centre"][2]]
    start = cursor = circle["geometric_owner"]
    require(start > 0 and circle["centre"][:2] == [0., 0.] and circle["normal"] == [0., 0., 1.]
            and circle["x_axis"] == [1., 0., 0.], "The Shell ring lacks the measured basis or owner")
    for _ in range(count):
        owner = shell.node(graph, cursor, "GEOMETRIC_OWNER")
        require(cursor not in owners and owner["shared_geometry"] == circle.index,
                "The Shell ring geometric-owner chain is inconsistent")
        trim = shell.node(graph, owner["owner"], "TRIMMED_CURVE")
        require(trim.index not in trims and trim["owner"] == body.index and trim["basis_curve"] == circle.index
                and trim["point_1"] == trim["point_2"] == point and (trim["parm_1"], trim["parm_2"]) == (0., 2 * pi),
                "A Shell trim alias has invalid ownership or endpoints")
        owners.add(cursor)
        trims.add(trim.index)
        cursor = owner["next"]
        require(shell.node(graph, cursor, "GEOMETRIC_OWNER")["previous"] == owner.index,
                "A Shell ring geometric-owner backlink changed")
    require(cursor == start, "The Shell ring has extra or missing owner aliases")
    return owners, trims


def ordinary_cavity(graph, saves):
    """Resolve the typed floor and inner wall plus every physical ring alias."""
    attrs = shell._identity_map(graph)
    faces = [(face, attrs[(face.index, "FACE_ID_2001")]) for face in graph.nodes.values() if face.name == "FACE"]
    # selector() has already authenticated all five face identities and their placements.
    wall, = (face for face, identity in faces if identity[:1] == (65,) and identity[4:5] == (74,))
    floor, = (face for face, identity in faces if identity[:1] == (65,) and identity[4:5] == (40,))
    pad_faces = [face.index for face, identity in faces if identity[0] == 74 or identity[0] == 40 and identity[-2:] == (0, 0)]
    require(len(pad_faces) == 2, "The Shell rollback lost its Pad faces")

    def face_circles(face):
        _, edges = shell._rings(graph, face)
        circles = []
        for index in edges:
            curve = graph.nodes[shell.node(graph, index, "EDGE")["curve"]]
            circles.append(shell.node(graph, curve["basis_curve"], "CIRCLE") if curve.name == "TRIMMED_CURVE" else curve)
        return sorted(circles, key=lambda circle: circle["centre"][2])

    lower, upper = face_circles(wall)
    require([circle.index for circle in face_circles(floor)] == [lower.index]
            and lower.index != upper.index and upper["centre"][2] == HEIGHT, "The Shell floor, wall and rim rings disagree")
    body = shell.node(graph, shell.node(graph, 1, "WORLD")["body"], "BODY")
    all_owners, all_trims, runs = set(), set(), {}
    for circle in (node for node in graph.nodes.values() if node.name == "CIRCLE"):
        owners, trims = _circle_aliases(graph, circle, body, saves + 1)
        require(not all_owners & owners and not all_trims & trims, "Two Shell circles claim one alias")
        all_owners.update(owners)
        all_trims.update(trims)
        runs[circle.index] = trims
    require(all_trims == _trim_chain(graph, body) == {n.index for n in graph.nodes.values() if n.name == "TRIMMED_CURVE"}
            and all_owners == {n.index for n in graph.nodes.values() if n.name == "GEOMETRIC_OWNER"},
            "A Shell alias is detached from the active body")
    return (wall["surface"], floor["surface"], lower.index, upper.index, runs[lower.index], runs[upper.index]), pad_faces


def rewrite_kernel(data, location, before, target):
    _, graph_codec = codecs()
    payload = data[shell.PARTITION]
    size = unpack_from("<I", payload, 20)[0]
    require(size in ROLLBACK_SIZE, "Unmeasured Shell primary layout")
    old_primary, end = frame(payload, size)
    delta = payload[end:]
    old_delta, delta_end = frame(delta, ROLLBACK_SIZE[size])
    require(delta_end == len(delta) and partition.kind_of(old_delta) == "deltas", "Expected one measured rollback packet")
    native = graph_codec["decode"](xt, old_primary)
    stock = xt.parse(old_primary, binary=True)
    require(len(native.nodes) == len(stock.nodes) == shell.PRIMARY_NODES_BY_SIZE[size] and native.encode(xt) == old_primary,
            "The native 13006 primary does not round-trip losslessly")
    saves = (size - 5878) // 388
    if saves:
        cavity, pad_faces = ordinary_cavity(stock, saves)
        source_marks = ordinary_epoch(stock, old_delta, data[shell.HISTORY], data[CONFIG], location, saves, pad_faces)
        growth = len(old_delta) - 3243
        heights = (1405 + 32 * saves, 1598 + 32 * saves, 1915 + growth)
        radii = (1630 + 32 * saves, 1759 + growth, 1971 + growth)
        before_fields, after_fields = kernel_fields(before, cavity), kernel_fields(target, cavity)
    else:
        source_marks = epoch(stock, old_delta, data[shell.HISTORY], data[CONFIG], location)
        heights, radii = (0x57d, 0x63e, 0x77b), (0x65e, 0x6df, 0x7b3)
        before_fields, after_fields = kernel_fields(before), kernel_fields(target)
    require("Boss-Extrude1".encode("utf-16be") in old_delta and all(
        unpack_from(">d", old_delta, offset)[0] == value
        for value, offsets in ((HEIGHT, heights), (RADIUS, radii))
        for offset in offsets), "Rollback packet does not contain the measured Pad geometry")
    for index, (name, fields) in before_fields.items():
        node = native.nodes[index]
        require(stock.nodes[index].name == name, "The measured cavity node type changed")
        for field, expected in fields.items():
            require(native.value(node, field) == expected, f"Unknown source cavity operand {index}.{field}")
            native.set_value(node, field, after_fields[index][1][field])
    primary = native.encode(xt)
    result = xt.parse(primary, binary=True)
    require(list(result.nodes) == list(stock.nodes), "The Shell kernel node order changed")
    for index, node in result.nodes.items():
        expected = stock.nodes[index].f | after_fields.get(index, (None, {}))[1]
        require(node.f == expected, f"Non-geometric data changed in node {index}")
    return framed(primary) + delta, source_marks


def keyword_value(t):
    return f"{t / .0254:.2f}".rstrip("0").rstrip(".").encode()


def _rewrite(source, target_mm):
    if target_mm is not None:
        require(isfinite(target_mm) and 2 <= target_mm <= 2.5, "Use the measured 2.0 to 2.5 mm interval")
    archive_codec, _ = codecs()
    original = archive_codec["parse_archive"](source)
    before_data = expanded(original)
    at, before, stamp = selector(before_data)
    target = before if target_mm is None or target_mm == before * 1000 else target_mm / 1000
    changed_partition, marks = rewrite_kernel(before_data, at, before, target)
    history = bytearray(before_data[shell.HISTORY])
    for offset, value in history_fields(target).items():
        pack_into("<d", history, at + offset, value)
    pmi = bytearray(before_data[PMI])
    pmi_offset = caption_offset(pmi, b"D1@Shell1", b"<DIM>", dimension_type=1)
    require(pmi_offset == 8966 and unpack_from(">d", pmi, pmi_offset)[0] == before, "The source Shell PMI value disagrees")
    pack_into(">d", pmi, pmi_offset, target)
    keywords = before_data[KEYWORDS]
    witness = list(MARK.finditer(keywords))
    require(len(witness) == 1 and witness[0][2] == keyword_value(before), "The source Shell keyword value disagrees")
    keywords = MARK.sub(lambda match: match[1] + keyword_value(target) + match[3], keywords)
    updates = {shell.HISTORY: bytes(history), shell.PARTITION: changed_partition, PMI: bytes(pmi), KEYWORDS: keywords}
    state = ShellSource(before * 1000, (0., 0., 15.), 33, 35, stamp, *marks, display_state(before_data))
    if before == target:
        return source, state
    encoded = archive_codec["rewrite_archive"](original, updates, relocate=True)
    recovered = expanded(archive_codec["parse_archive"](encoded))
    require(recovered == before_data | updates and selector(recovered) == (at, target, stamp)
            and display_state(recovered) == state.display_present,
            "The rewritten candidate failed its exact member, owner and geometry re-read")
    return encoded, state


def inspect(source: bytes) -> ShellSource:
    """Qualify the existing source history, selectors, model, geometry and epoch."""
    return _rewrite(source, None)[1]


def rewrite(source: bytes, thickness_mm: float) -> bytes:
    """Rewrite driving records and exact analytic geometry, preserving the source archive envelope."""
    return _rewrite(source, thickness_mm)[0]


def rewrite_for_save(source: bytes, thickness_mm: float) -> bytes:
    """Return exact source bytes on no-op or evict stale display data after a thickness edit."""
    rewritten = rewrite(source, thickness_mm)
    return source if rewritten is source else omit_stale_display(rewritten)


