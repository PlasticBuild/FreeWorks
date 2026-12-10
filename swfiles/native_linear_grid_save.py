# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write native grid settings with the linked mirror datum."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations
import json
from math import hypot, isfinite, sqrt
from pathlib import Path
import re
from struct import error as StructError, pack, pack_into, unpack_from

from .native_archive_cache import DISPLAY, omit_display
from .native_configured_cut_records import tools
from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, caption_offset, caption_string, short_string
from .native_linear_grid_attribution import attribute_cuts, grid_identity
from .native_linear_grid_notches import append_notches, remove_notches
from .native_linear_grid_plate import (
    BOSS_HEIGHT, keyword_label, move_depth, move_stock_edge, plate_drivers, rewrite_dimensions, stock_edge_points,
)
from .native_patterned_cut_radius_rollback import frame, frames
from .native_patterned_cut_topology import append_bores, remove
from .native_straight_weldment_save import near, set_words
from .native_supporting_formats.iso_pipe_profile import require
from .native_weldment_frame_save import displayed
from .part_save_version import read_format
from .sldtree.archive import read_names, read_scalars
from .sldtree.linear_grid import (
    FEATURE_LABELS, LAYOUTS, LINE_REF, MIRROR_PLANE_REF, REPEAT_ITEM, SKIP_ARRAY, SKIP_ITEM, SKIP_OFFSET, SKIP_TAIL,
    feature_records, name_shift, skip_array_size, skipped_records,
)


MARKER = "FreeWorksNativeLinearGrid"
HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
KEYWORDS = "swXmlContents/KeyWords"
LIGHTWEIGHT = "Contents/Config-0-LWDATA"
PATTERN_NAME = FEATURE_LABELS[47]
SKIP_RESIZE_COUNTS = tuple((columns, rows) for columns in range(2, 7) for rows in range(2, 6))
COUNT_FIELDS = ((1648, 2021, 2045), (4888, 5261, 5285))
PITCH_FIELDS = ((3148, 3537, 3561, 3707, 3731), (6388, 6777, 6801, 6947, 6971))
DIMENSION_CENTERS = (3203, 6451)
PLANE_FIELDS = ((283, 323, 1618, 1649, 2177, 2201), (460, 1846, 2007, 2031))
MIRROR_FIELDS = ((1029,), (1166,))
LIGHTWEIGHT_FIELDS = ((1479, 1527, 1551, 1575), (1703,))
DELTA_CYLINDERS = (
    (2442, 1, 0, 0., True, "003300bc"), (3226, 2, 0, 0., True, "003300ca"),
    (3330, 0, 1, 0., True, "00330035"), (3434, 1, 1, 0., True, "00330008"),
    (3538, 2, 1, 0., True, "001000ff"), (12665, 1, 0, 0., False, "003300e2"),
    (12769, 1, 0, 0., True, "00510000"), (13075, 2, 1, .008, False, "00460006"),
)
XML_PATTERN = rb'<Feature id="47" Name="%s" Type="LPattern">(?P<dims>[^<]*(?:<Dimension Name="D[1-4]">[0-9.]+</Dimension>\s*){4})</Feature>'
XML_PLANE = rb'(<Feature id="49" Name="%s" Type="Plane">\s*<Dimension Name="D1">)([0-9.]+)(</Dimension>\s*</Feature>)'


@dataclass(frozen=True)
class Grid:
    counts: tuple[int, int]
    pitches: tuple[float, float]
    datum: float
    forward: bool = True
    width: float = .120
    height: float = .080
    depth: float = .008
    skipped: tuple[tuple[int, int], ...] = ()

    @property
    def plate_size(self):
        return self.width, self.height, self.depth

    def centers(self):
        step = self.pitches[1] if self.forward else -self.pitches[1]
        return {(i, j): (.015 + i * self.pitches[0], .015 + j * step)
                for i in range(self.counts[0]) for j in range(self.counts[1])
                if .015 + j * step > -.004 and (i, j) not in self.skipped}

    def notches(self):
        return {cell for cell, (_, y) in self.centers().items() if y < .004}

    @property
    def mirrored_boss_x(self):
        return 2 * self.datum - .020

    def matches(self, other):
        return (self.counts == other.counts and self.skipped == other.skipped
                and self.forward == other.forward and near(self.datum, other.datum)
                and all(near(a, b) for a, b in zip(self.plate_size, other.plate_size))
                and all(near(a, b) for a, b in zip(self.pitches, other.pitches)))


def qualify(grid):
    columns, rows = grid.counts
    require(grid.counts in SKIP_RESIZE_COUNTS, "Choose two to six columns and two to five rows")
    require(tuple(sorted(set(grid.skipped))) == grid.skipped
            and all(0 <= i < columns and 0 <= j < rows and (i, j) != (0, 0) for i, j in grid.skipped),
            "Skipped pattern cells must be unique, in range, and exclude the seed")
    require(all(isfinite(p) and p > 0 for p in (*grid.pitches, grid.datum)), "Choose positive pattern pitches and mirror offset")
    require(all(isfinite(size) and size > 0 for size in grid.plate_size), "Choose positive plate dimensions")
    require(grid.width > .026 and grid.height > .071, "Keep both bosses within the plate outline")
    require(grid.forward or (grid.pitches[1] > .011 and not near(grid.pitches[1], .019)),
            "The reversed rows must leave a single row of edge notches or clear the plate")
    bores = tuple(grid.centers().values())
    mirror_x = grid.mirrored_boss_x
    require(.006 < mirror_x < grid.width - .006 and abs(mirror_x - .020) > .012,
            "The mirrored boss must stay on the plate and separate from the seed boss")
    require(all(.004 < x < grid.width - .004 and -.004 < y < grid.height - .004 for x, y in bores)
            and all(hypot(a - x, b - y) > .008 for (a, b), (x, y) in combinations(bores, 2))
            and all(hypot(x - pin, y - .065) > .010 for x, y in bores for pin in (.020, mirror_x)),
            "The bores must stay separate and clear of the plate edges and both bosses")


def read_drivers(history, *, names=None):
    if names is None:
        names = read_names(history)
    features = feature_records(names)
    pattern, plane, mirror = (features[identity] for identity in (47, 49, 57))
    start, end, last = pattern.offset, plane.offset, mirror.offset
    pattern_bytes, plane_bytes, mirror_bytes = (name_shift(row) for row in (pattern, plane, mirror))
    block = history[start:end]
    line = block.find(LINE_REF)
    require(history[start - 12:start] == b"moLPattern_c" and line >= 7415 + pattern_bytes
            and block.count(LINE_REF) == 1 and len(block) >= line + (11500 - 7427)
            and block[line - 5] in (0, 1) and block[line - 4:line] == bytes(4),
            "The native writer requires the measured two-direction pattern")
    shift = line - 7427
    counts = []
    for (at, first, second), identity in zip(COUNT_FIELDS, (41, 43)):
        count, _, _, owner = unpack_from("<IBHI", block, at + shift)
        require(owner == identity and all(unpack_from("<d", block, at + shift)[0] == count for at in (first, second)),
                "The native pattern count records disagree")
        counts.append(count)
    skips = skipped_records(block, counts, name_bytes=pattern_bytes)
    skip_shift = skip_array_size(len(skips)) - skip_array_size(0)
    require(line - skip_shift - pattern_bytes in (7415, 7427), "The native pattern skip list shifted unrelated drivers")
    records = read_scalars(history, names)
    scalars = {row.object_id: row for row in records if start < row.offset < end}
    require(all(key in scalars and scalars[key].offset == start + fields[0] + shift
                for key, fields in zip((42, 44), PITCH_FIELDS)), "The two pitch drivers changed layout")
    plane_scalars = [row for row in records if row.object_id == 48 and row.offset == end + plane_bytes + 1618]
    require(len(plane_scalars) == 1 and history[last - 17:last] == b"moMirrorPattern_c",
            "The mirror datum driver or linked mirror changed layout")
    values = Grid(tuple(counts), (scalars[42].value, scalars[44].value), plane_scalars[0].value,
                  bool(block[line - 5]), *(row.value for row in plate_drivers(features, records)),
                  skipped=skips)
    qualify(values)
    shifts = [offset - 923 for _, offset in LAYOUTS[17000][1]
              if history.startswith(MIRROR_PLANE_REF, last + mirror_bytes + offset)]
    require(len(shifts) == 1, "The native mirror datum reference changed")
    mirror_shift, = shifts
    return (start + shift, end + plane_bytes, last + mirror_bytes + mirror_shift, start + pattern_bytes), values


def move_notch_endpoints(graph, before, after, notches, width, depth):
    endpoints = {}
    for cell in notches:
        x, y = before[cell]
        new_x, new_y = after[cell]
        old_chord = sqrt(.004**2 - y**2)
        new_chord = sqrt(.004**2 - new_y**2)
        for side in (-1, 1):
            endpoints[cell, side] = (x + side * old_chord, new_x + side * new_chord)
    moved = Counter()
    for node in graph.nodes.values():
        if node.kind not in (29, 30):
            continue
        x, y, z = graph.value(node, "pvec")
        if not near(y, 0.) or near(x, 0.) or near(x, width):
            continue
        matches = [(key, replacement) for key, (current, replacement) in endpoints.items() if near(x, current)]
        require(len(matches) == 1 and any(near(z, height) for height in (0., depth)),
                "A notch boundary has an unexpected endpoint")
        if node.kind == 30:
            direction = graph.value(node, "direction")
            require(near(z, 0.) and near(abs(direction[2]), 1.), "A notch boundary line is no longer vertical")
        (key, replacement), = matches
        moved[key, node.kind, 0. if near(z, 0.) else depth] += 1
        graph.set_value(node, "pvec", [replacement, y, z])
    expected = {(key, kind, z): 1 for key in endpoints for kind, z in ((29, 0.), (29, depth), (30, 0.))}
    require(moved == expected, "The notch boundary no longer has its paired vertices and vertical edges")


def rewrite_partition(payload, codec, xt, old, new):
    packed = frames(payload, variable=True)
    primary = packed[0][2]
    graph = codec["decode"](xt, primary)
    before, after = old.centers(), new.centers()
    notches = old.notches()
    new_notches = new.notches()
    require(graph.schema_name == "SCH_3501256_35102_13006" and graph.encode(xt) == primary
            and sum(node.kind == 14 for node in graph.nodes.values()) == 10 + len(before) + len(notches),
            "The active graph is outside the measured separate-bore pattern topology")
    stock_edges = [(axis, previous, chosen, stock_edge_points(graph, axis, previous))
                   for axis, (previous, chosen) in enumerate(zip(old.plate_size[:2], new.plate_size[:2]))
                   if not near(previous, chosen)]
    depth_changed = not near(old.depth, new.depth)
    depth = old.depth
    rebuild_clipped = notches != new_notches
    rebuilt_cells = (new_notches | notches) & after.keys() if rebuild_clipped else set()
    generated = (after.keys() - before.keys()) | rebuilt_cells
    binding = grid_identity(graph, before) if generated else None
    if notches and rebuild_clipped:
        # The clipped row shares two cap outlines and one segmented stock wall.
        # Restore that boundary before rebuilding the row with native cell producers.
        remove_notches(graph, [before[cell] for cell in sorted(notches)], old.width, depth)
        before = {cell: center for cell, center in before.items() if cell not in notches}
        notches = set()
    created = [after[cell] for cell in sorted(new_notches - notches)]
    if created:
        after = {cell: center for cell, center in after.items() if cell not in new_notches}
    records = {}
    for identity, node in graph.nodes.items():
        if node.kind not in (31, 51) or not near(graph.value(node, "radius"), .004):
            continue
        property_name = "centre" if node.kind == 31 else "pvec"
        x, y, z = graph.value(node, property_name)
        matches = [cell for cell, (a, b) in before.items() if near(x, a) and near(y, b)]
        direction = graph.value(node, "normal" if node.kind == 31 else "axis")
        require(len(matches) == 1 and any(near(z, height) for height in (0., depth))
                and near(abs(direction[2]), 1.), "An active bore carrier changed location or orientation")
        cell, = matches
        role = cell, node.kind, depth if node.kind == 31 and near(z, depth) else 0.
        require(role not in records, "A native bore carrier has more than one owner")
        records[role] = identity
        if cell in after:
            graph.set_value(node, property_name, [*after[cell], z])
    expected = {(cell, kind, z) for cell in before for kind, z in ((31, 0.), (31, depth), (51, 0.))}
    require(records.keys() == expected, "The native graph has incomplete or overlapping bores")
    removed = [records[cell, kind, z] for cell in sorted(before.keys() - after.keys())
               for kind, z in ((51, 0.), (31, 0.), (31, depth))]
    if removed:
        remove(graph, removed, depth)
    added = [after[cell] for cell in sorted(after.keys() - before.keys())]
    if added:
        append_bores(graph, added, depth, .004)
    if created:
        append_notches(graph, created, old.width, depth)
    if binding is not None:
        attribute_cuts(graph, binding, new.centers(), generated, new_notches, new.counts[1])
    if notches:
        move_notch_endpoints(graph, before, after, notches, old.width, depth)
    old_pin, new_pin = old.mirrored_boss_x, new.mirrored_boss_x
    pin = Counter()
    for node in graph.nodes.values():
        if node.kind not in (31, 50, 51):
            continue
        prop = "centre" if node.kind == 31 else "pvec"
        x, y, z = graph.value(node, prop)
        if not (near(x, old_pin) and near(y, .065)):
            continue
        require(node.kind == 50 or near(graph.value(node, "radius"), .006), "The mirrored boss has a different radius")
        require(near(z, depth) or near(z, depth + BOSS_HEIGHT), "Unexpected mirror boss elevation")
        pin[node.kind, near(z, depth)] += 1
        graph.set_value(node, prop, [new_pin, y, z])
    require(pin == {(31, True): 1, (31, False): 1, (50, False): 1, (51, False): 1},
            "The native mirrored boss boundary is ambiguous")

    for axis, previous, chosen, carriers in stock_edges:
        move_stock_edge(graph, carriers, axis, previous, chosen)
    if depth_changed:
        move_depth(graph, depth, new.depth, len(new.centers()), len(new_notches))
    result = frame(graph.encode(xt))
    # SOLIDWORKS regenerates earlier stages from the history after stock or topology changes.
    if (stock_edges or depth_changed or not near(depth, .008) or len(packed) == 1
            or old.counts != (3, 2) or old.counts != new.counts or not (old.forward and new.forward)
            or old.skipped or new.skipped):
        return result
    delta = packed[1][2]
    require(len(delta) == 13387, "The six-bore rollback frame changed size")
    rollback = bytearray(delta)
    for offset, i, j, height, legacy, owner in DELTA_CYLINDERS:
        point = unpack_from(">10d", delta, offset)
        axes = (0., 0., 1., .004, 1., 0., 0.) if legacy else (0., 0., 1., 1., 0., 0., .004)
        require(delta[offset - 3:offset] == b"\x01\x01\x2b" and point[3:] == axes
                and delta.startswith(bytes.fromhex(owner), offset + 80)
                and all(near(a, b) for a, b in zip(point[:3], (*before[i, j], height))),
                "A native rollback bore is no longer bound to its original record")
        pack_into(">2d", rollback, offset, *after[i, j])
    return result + frame(rollback)


def change_pmi(pmi, name, old, new):
    head = b"\xa7cadText" + caption_string(name) + MAP_HEAD + short_string(b"Linear") + MAP_TAIL + b"\x02" + VALUE
    require(pmi.count(head) == 1, "Expected a single PMI value for each original driver")
    offset = pmi.index(head) + len(head)
    require(near(unpack_from(">d", pmi, offset)[0], old)
            and pmi.startswith(b"\xa7dimText\xa5<DIM>\xa7dimType\x01", offset + 8), "A native driver PMI value differs")
    pack_into(">d", pmi, offset, new)


def rewrite_labels(streams, old, new, pattern_name, plane_name):
    keywords = streams[KEYWORDS]
    patterns = list(re.finditer(XML_PATTERN % keyword_label(pattern_name), keywords))
    require(len(patterns) == 1, "Expected one native pattern keyword entry")
    pattern, = patterns
    dims = pattern["dims"]
    pmi = bytearray(streams[PMI])
    for i, (previous, chosen) in enumerate(zip((*old.counts, *old.pitches), (*new.counts, *new.pitches)), 1):
        xml = re.compile(rb'(<Dimension Name="D%d">)([0-9.]+)(</Dimension>)' % i)
        rows = list(xml.finditer(dims))
        old_text, new_text = (str(v).encode() if i <= 2 else displayed(v) for v in (previous, chosen))
        require(len(rows) == 1 and rows[0][2] == old_text, "A native pattern driver keyword differs")
        dims = xml.sub(lambda row: row[1] + new_text + row[3], dims)
        name = f"D{i}@{pattern_name}".encode()
        if i <= 2:
            slot = caption_offset(pmi, name, b"<DIM>", b"", dimension_type=1)
            require(unpack_from(">d", pmi, slot)[0] == previous, "A native pattern count PMI value differs")
            pack_into(">d", pmi, slot, chosen)
        else:
            change_pmi(pmi, name, previous, chosen)
    begin, end = pattern.span("dims")
    keywords = keywords[:begin] + dims + keywords[end:]
    xml_plane = re.compile(XML_PLANE % keyword_label(plane_name))
    planes = list(xml_plane.finditer(keywords))
    require(len(planes) == 1 and planes[0][2] == displayed(old.datum), "The native mirror datum keyword differs")
    keywords = xml_plane.sub(lambda row: row[1] + displayed(new.datum) + row[3], keywords)
    change_pmi(pmi, f"D1@{plane_name}".encode(), old.datum, new.datum)
    return keywords, bytes(pmi)


def datum_words(origin, fields, old, new):
    return [(origin + offset, sign * old, sign * new)
            for sign, offsets in zip((1, -1), fields) for offset in offsets]


def rebind_skip_ordinals(history, start, old_count, new_count):
    """Retarget archive object and class references after the skip list changes size."""
    # The nonempty list declares two classes and stores its own object and
    # one object per skipped cell. The following references use those ordinals.
    old_shift = 3 + old_count if old_count else 0
    new_shift = 3 + new_count if new_count else 0
    owners = feature_records(read_names(history))
    edited = bytearray(history)

    def rebind(at, baseline):
        require(unpack_from("<H", history, at)[0] == baseline + old_shift,
                "A native skip-dependent archive ordinal did not match")
        pack_into("<H", edited, at, baseline + new_shift)

    # These offsets count from the feature name with the entire list omitted.
    feature = start + skip_array_size(old_count)
    require(history.startswith(LINE_REF, feature + 7425), "The skip-dependent pattern layout is unmeasured")
    for offset, baseline in ((4179, 0x81c6), (4846, 0x81c9), (4852, 0x81cb), (7873, 0x81e1), (7875, 0x81e3)):
        rebind(feature + offset, baseline)
    # The source history can retain a smaller set of clipping records
    # after a native direction change, even if its current solid is clear.
    # Bind by signature because the preceding preview has variable length.
    ref = pack("<H", 0x821c + old_shift) + b"\0\0\x16\x81\x19\x01\x2f\0\0\0"
    sketch, pin = owners[50].offset, owners[56]
    attachments = list(re.finditer(re.escape(ref), history[sketch:pin.offset]))
    attachment_count = len(attachments)
    profile_shift = {32: 0, 35: 24, 44: 87, 49: 124, 50: 126}.get(attachment_count)
    if 39 <= attachment_count <= 99 and (attachment_count - 39) % 3 == 0:
        # Each additional round-cut attachment group carries three references
        # and allocates fifteen archive ordinals ahead of the dependent boss.
        profile_shift = 50 + 5 * (attachment_count - 39)
    require(profile_shift is not None, "The native boss sketch attachment records changed")
    for match in attachments:
        rebind(sketch + match.start(), 0x821c)
    pin_data = pin.offset + name_shift(pin)
    for offset, baseline in ((50, 0x212), (724, 0x830e), (856, 0x2fd), (864, 0x2fd),
                             (918, 0x30f), (920, 0x311), (984, 0x314), (986, 0x316),
                             (990, 0x318), (1070, 0x2fd)):
        rebind(pin_data + offset, baseline + (profile_shift if offset != 50 else 0))
    mirror = owners[57].offset + name_shift(owners[57])
    mirror_reference = 0x2fd + profile_shift
    signature = (b"\x56\x80\x01\x00" + pack("<H", mirror_reference + old_shift)
                 + b"\x56\x80\x00\x00\x01\x00\x00\x00")
    layouts = ((606, ()), (638, (412,)), (670, (412, 488)))
    matches = [(offset, refs) for offset, refs in layouts if history.startswith(signature, mirror + offset - 4)]
    require(len(matches) == 1, "The native mirror back-reference does not match")
    (offset, refs), = matches
    for ref_offset in refs:
        require(history.startswith(ref, mirror + ref_offset), "The native mirror sketch reference does not match")
        rebind(mirror + ref_offset, 0x821c)
    rebind(mirror + offset, mirror_reference)
    return bytes(edited)


def replace_skip_array(history, start, old, new):
    at = start + SKIP_OFFSET
    size = skip_array_size(len(old))
    head = SKIP_ARRAY if old else bytes(2)
    require(history.startswith(head, at) and history.startswith(SKIP_TAIL, at + size),
            "The native pattern skip array is outside the measured layout")
    if len(old) != len(new):
        history = rebind_skip_ordinals(history, start, len(old), len(new))
    replacement = bytes(2)
    if new:
        replacement = SKIP_ARRAY + pack("<H", len(new)) + b"".join(
            (SKIP_ITEM if index == 0 else REPEAT_ITEM) + pack("<II9x", *cell)
            for index, cell in enumerate(new)
        )
    return history[:at] + replacement + history[at + size:]


def rewrite(data, new, *, labels=None):
    from .sw2fc import xt

    archive, codec = tools()
    parse = archive["parse_archive"]
    original = parse(data)
    streams = {name: row.expanded for name, row in original.streams.items()}
    require({name for name in streams if name.endswith("-ResolvedFeatures")} == {HISTORY}
            and {name for name in streams if re.fullmatch(r"Contents/Config-\d+-Partition", name)} == {PARTITION},
            "Expected a single native pattern configuration")
    history = streams[HISTORY]
    names = read_names(history)
    features = feature_records(names)
    (owner, datum, mirror, start), old = read_drivers(history, names=names)
    qualify(new)
    require(len(new.centers()) > 1, "Keep at least one pattern copy that cuts the plate for SOLIDWORKS rebuild")
    rename = bool(labels and any(name != features[key].value for key, name in labels.items()))
    if old.matches(new) and not rename:
        return data
    changes = {}
    geometry_changed = not old.matches(new)
    if geometry_changed:
        edits = [(owner + offset, previous, chosen)
                 for offsets, previous, chosen in zip(PITCH_FIELDS, old.pitches, new.pitches) for offset in offsets]
        edits.extend(((owner + DIMENSION_CENTERS[0], .015 + old.pitches[0], .015 + new.pitches[0]),
                      (owner + DIMENSION_CENTERS[1], .015 + (old.pitches[1] if old.forward else -old.pitches[1]),
                       .015 + (new.pitches[1] if new.forward else -new.pitches[1]))))
        edits += datum_words(datum, PLANE_FIELDS, old.datum, new.datum)
        edits += datum_words(mirror, MIRROR_FIELDS, old.datum, new.datum)
        for (_, first, second), previous, chosen in zip(COUNT_FIELDS, old.counts, new.counts):
            edits.extend(((owner + first, previous, chosen), (owner + second, previous, chosen)))
        updated = bytearray(set_words(history, edits))
        for (offset, _, _), chosen in zip(COUNT_FIELDS, new.counts):
            pack_into("<I", updated, owner + offset, chosen)
        updated[owner + 7422] = new.forward
        lightweight = streams[LIGHTWEIGHT]
        plane_bytes = name_shift(features[49])
        require(len(lightweight) == 1825 + plane_bytes, "The native lightweight datum layout differs")
        keywords, pmi = rewrite_labels(streams, old, new, features[47].value, features[49].value)
        changes = {
            HISTORY: bytes(updated),
            PARTITION: rewrite_partition(streams[PARTITION], codec, xt, old, new),
            KEYWORDS: keywords,
            PMI: pmi,
            LIGHTWEIGHT: set_words(lightweight, datum_words(plane_bytes, LIGHTWEIGHT_FIELDS, old.datum, new.datum)),
        }
        if any(not near(a, b) for a, b in zip(old.plate_size, new.plate_size)):
            rewrite_dimensions(streams, changes, history_key=HISTORY, keywords_key=KEYWORDS, lightweight_key=LIGHTWEIGHT,
                               pattern=owner, plane=datum, old=old, new=new)
        if old.skipped != new.skipped:
            changes[HISTORY] = replace_skip_array(changes[HISTORY], start, old.skipped, new.skipped)
    if rename:
        from .native_grid_labels import rename_streams

        changes = rename_streams(streams, changes, labels)
    rewritten = parse(archive["rewrite_archive"](original, changes, relocate=True))
    result = omit_display(archive, rewritten)
    expected = streams | changes
    expected.pop(DISPLAY, None)
    require({name: row.expanded for name, row in parse(result).streams.items()} == expected
            and read_drivers(expected[HISTORY])[1] == (new if geometry_changed else old),
            "The native pattern failed archive readback")
    return result


def forward_direction(grid):
    support, subnames = grid.Direction2
    edge = support.Shape.getElement(subnames[0])
    require(near(abs(edge.Curve.Direction.y), 1.), "The native second direction must remain linked to the original plate edge")
    return (edge.Curve.Direction.y > 0) != grid.Reversed2


def grid_values(grid, plane, width=.120, height=.080, depth=.008, *, offset_mm=None):
    offset = plane.D1.Value if offset_mm is None else offset_mm
    counts = grid.Occurrences, grid.Occurrences2
    from .native_grid_pattern import skipped_cells

    skips = skipped_cells(getattr(grid, "SkippedInstances", ()), counts)
    return Grid(counts, (grid.Offset.Value / 1000, grid.Offset2.Value / 1000),
                offset / 1000, forward_direction(grid), width, height, depth, skipped=skips)


def tracked_objects(doc, stamp):
    names = stamp.get("objects")
    if names is None:
        return None
    require(names.keys() == set(FEATURE_LABELS.values()), "The original grid feature identities are incomplete")
    roles = {role: doc.getObject(name) for role, name in names.items()}
    if roles[PATTERN_NAME] is None and stamp.get("stock_pattern"):
        roles[PATTERN_NAME] = doc.getObject(stamp["stock_pattern"])
    require(None not in roles.values() and len(set(roles.values())) == len(roles),
            "Keep the original features in the editable grid")
    return roles


def live_model(doc, *, reindexed_cap=False, additional_editable=None, stable_subelements=None, omitted_objects=(),
               restored=False, restored_drawing_view=None, editable_width=False, editable_stock=False,
               feature_roles=None, feature_labels=None, editable_labels=False, outline_axes=("D1", "D2"), offset_mm=None,
               stable_object_order=False, stable_origin_labels=False):
    from FreeCAD import Vector
    from Part import Plane

    from .native_ujoint_bundle import _model_state

    def feature(label):
        if feature_roles is not None:
            return feature_roles[label]
        obj, = doc.getObjectsByLabel(feature_labels.get(label, label) if feature_labels else label)
        return obj

    grid = feature(PATTERN_NAME)
    from .native_grid_pattern import SkippedGridPattern

    skipped_pattern = isinstance(getattr(grid, "Proxy", None), SkippedGridPattern)
    counts = (grid.Occurrences, grid.Occurrences2)
    if not skipped_pattern:
        require(grid.TypeId == "PartDesign::LinearPattern" and grid.Mode == grid.Mode2 == "Spacing",
                "Expected a uniform linear pattern with the original two directions")
        require(len(grid.SpacingPattern) < 2 and len(grid.SpacingPattern2) < 2
                and all(values == [-1.] * (count - 1) for values, count in zip((grid.Spacings, grid.Spacings2), counts)),
                "Per-instance spacing edits are outside the native pattern layout")
    # Recompute refreshes result shapes. Other drivers and support selections must still match.
    cut = feature("Cut-Hole")
    sketch = feature("SK_Boss")
    pin = feature("Boss-Pin")
    mirror = feature("Mirror-Pin")
    plane = feature("Plane-Mid")
    body, = (obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body" and obj.Tip == mirror)
    permitted = {grid.Name: {"Shape", "PreviewShape", "SuppressedShape", "Offset", "Offset2", "Length", "Length2",
                             "Occurrences", "Occurrences2", "Spacings", "Spacings2", "Reversed2"},
                 cut.Name: {"AddSubShape"}, sketch.Name: {"Shape"}, pin.Name: {"Shape"},
                 mirror.Name: {"Shape", "PreviewShape", "SuppressedShape"},
                 plane.Name: {"D1", "Shape", "Placement"}, body.Name: {"Shape"}}
    if skipped_pattern:
        permitted[grid.Name].add("SkippedInstances")
    if editable_labels:
        for obj in feature_roles.values():
            permitted.setdefault(obj.Name, set()).add("Label")
    if stable_origin_labels:
        for item in body.Origin.OriginFeatures:
            if item.TypeId == "App::Plane":
                permitted.setdefault(item.Name, set()).add("Label")
    if additional_editable:
        for name, properties in additional_editable.items():
            permitted.setdefault(name, set()).update(properties)
    if restored:
        # FCStd reload can replace binary shape caches without changing their
        # driving sketches or feature definitions. write_member checks the
        # live solid against the exact output, independently of these caches.
        derived_types = ("PartDesign::Plane", "Sketcher::SketchObject", "PartDesign::Pad", "PartDesign::Pocket")
        for obj in doc.Objects:
            if obj.TypeId in derived_types:
                permitted.setdefault(obj.Name, set()).update(("Shape", "AddSubShape"))
    frame = plane.Placement
    offset = plane.D1.Value if offset_mm is None else offset_mm
    require((frame.Base - Vector(offset, 0., 0.)).Length < 1e-7
            and (frame.Rotation.multVec(Vector(1., 0., 0.)) - Vector(0., 0., -1.)).Length < 1e-9
            and (frame.Rotation.multVec(Vector(0., 0., 1.)) - Vector(1., 0., 0.)).Length < 1e-9,
            "The mirror plane must remain driven by its original offset")
    outline = feature("SK_Plate")
    pad = feature("Boss-Plate")
    width_mm, height_mm = (outline.getDatum(name).Value for name in outline_axes)
    depth_mm = pad.Length.Value
    values = grid_values(grid, plane, width_mm / 1000, height_mm / 1000, depth_mm / 1000, offset_mm=offset)
    qualify(values)
    supports = [(sketch, grid)] if values.notches() or reindexed_cap else []
    if editable_stock:
        hole = feature("SK_Hole")
        permitted[pad.Name].add("Length")
        supports = [(hole, pad), (sketch, grid)]
    for profile, support in supports:
        # FreeCAD can renumber the same top face as the boundary changes.
        message = f"{profile.Label} must stay attached to the original top face"
        links = profile.AttachmentSupport
        require(len(links) == 1 and links[0][0] == support and len(links[0][1]) == 1, message)
        cap = support.Shape.getElement(links[0][1][0])
        require(cap.ShapeType == "Face" and isinstance(cap.Surface, Plane)
                and abs(cap.BoundBox.ZMin - depth_mm) < 1e-7 and abs(cap.BoundBox.ZMax - depth_mm) < 1e-7
                and (cap.normalAt(0., 0.) - Vector(0., 0., 1.)).Length < 1e-9, message)
        allowed = permitted.setdefault(profile.Name, set())
        allowed.add("AttachmentSupport")
        if editable_stock:
            placement = profile.Placement
            require((placement.Base - Vector(0., 0., depth_mm)).Length < 1e-7
                    and (placement.Rotation.multVec(Vector(1., 0., 0.)) - Vector(1., 0., 0.)).Length < 1e-9
                    and (placement.Rotation.multVec(Vector(0., 1., 0.)) - Vector(0., 1., 0.)).Length < 1e-9, message)
            allowed.add("Placement")
    if feature_roles is not None and not editable_labels:
        # A newly authored model has no source fingerprint to compare.
        return None, values
    dimensions = (width_mm, height_mm) if editable_stock else (width_mm,) if editable_width else ()
    return _model_state(doc, editable_properties=permitted, stable_subelements=stable_subelements,
                        omitted_objects=omitted_objects, restored_grid=restored,
                        restored_drawing_view=restored_drawing_view,
                        stable_object_order=stable_object_order,
                        stock_outline=(outline, dimensions) if dimensions else None), values


def remember(doc, path):
    try:
        if read_format(path) != 17000:
            return
        data = Path(path).read_bytes()
        archive, _ = tools()
        native = archive["parse_archive"](data).streams[HISTORY].expanded
        names = read_names(native)
        _, old = read_drivers(native, names=names)
        labels = {FEATURE_LABELS[identity]: record.value for identity, record in feature_records(names).items()}
        roles = {}
        for role, label in labels.items():
            feature, = doc.getObjectsByLabel(label)
            roles[role] = feature
        stamp, active = live_model(doc, reindexed_cap=True, restored=True, editable_stock=True,
                                   stable_origin_labels=True, feature_roles=roles, editable_labels=True)
        require(old.matches(active), "The editable pattern differs from its native history")
    except (AttributeError, KeyError, OSError, StructError, ValueError):
        return
    markers = {"sha256": sha256(data).hexdigest(), "model": stamp, "model_version": 5,
               "notches": len(old.notches()), "cap_binding": True,
               "objects": {role: feature.Name for role, feature in roles.items()}}
    labels = {role: label for role, label in labels.items() if role != label}
    if labels:
        markers["labels"] = labels
    doc.Meta = {**doc.Meta, MARKER: json.dumps(markers, sort_keys=True)}


def write(doc, body, source, target):
    stamp = json.loads(doc.Meta[MARKER])
    data = source.read_bytes()
    require(sha256(data).hexdigest() == stamp["sha256"], "The native pattern source changed after Open")
    version = stamp.get("model_version")
    roles = tracked_objects(doc, stamp)
    model, new = live_model(doc, reindexed_cap=stamp.get("cap_binding", bool(stamp.get("notches", 0))),
                            restored=version in (2, 3, 4, 5), editable_width=version == 3, editable_stock=version in (4, 5),
                            stable_object_order=stamp.get("stable_object_order", False), stable_origin_labels=version == 5,
                            feature_labels=stamp.get("labels"), feature_roles=roles, editable_labels=roles is not None)
    require(model in (stamp["model"], stamp.get("stock_model")),
            "Keep the original plate and feature definitions except for supported dimensions, pattern settings and mirror offset")
    labels = {key: roles[role].Label for key, role in FEATURE_LABELS.items()} if roles is not None else None
    write_member(body, data, target, new, labels=labels)
    require(source.read_bytes() == data, "The native pattern source changed during Save As")


def write_member(body, data, target, new, *, labels=None):
    with target.open("xb") as output:
        output.write(rewrite(data, new, labels=labels))
    verify_member(body, target, new)


def verify_member(body, target, new):
    from .body_transform import matches_solid
    from .part import exact_bodies, reference_shape
    from .sldtree import read_tree

    tree = read_tree(str(target))
    require(tree and tree.get("native_linear_grid"), "The staged part lost its editable pattern")
    outline, pad, _, _, pattern, saved_plane, _, _, _ = tree["features"][3:]
    dimensions = {value["axis"]: value for value in outline["sketch"]["dimensions"]}
    require(tuple(pattern[f"D{i}TotalInstances"] for i in (1, 2)) == new.counts
            and tuple(pattern.get("skipped_cells", ())) == new.skipped
            and pattern["reverse_second"] == new.forward
            and all(near(pattern[f"D{i}Spacing"] / 1000, pitch) for i, pitch in enumerate(new.pitches, 1))
            and near(saved_plane["native_x_offset"] / 1000, new.datum)
            and all(dimensions[axis]["driving"] and near(dimensions[axis]["system_value"], size)
                    for axis, size in (("x", new.width), ("y", new.height)))
            and near(pad["depth"] / 1000, new.depth)
            and matches_solid(body.Shape, reference_shape(exact_bodies(str(target), use_bridge=False))),
            "The staged part disagrees with the editable pattern or its solid")
