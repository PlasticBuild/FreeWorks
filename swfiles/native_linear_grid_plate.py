# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and update the rectangular stock dimensions of the native grid part."""

from collections import Counter
import re
from math import isfinite
from struct import pack_into, unpack_from
from xml.sax.saxutils import escape

from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, caption_string, short_string
from .native_straight_weldment_save import near, set_words
from .native_supporting_formats.iso_pipe_profile import require
from .native_weldment_frame_save import displayed
from .sldtree.archive import read_names, read_scalars
from .sldtree.linear_grid import feature_records, name_shift


_WIDTH_WORDS = (439, 763, 1813, 3250, 3274, 3420, 3444)
_HEIGHT_WORDS = (609, 771, 1954, 4723, 4747, 4885, 4909)
BOSS_HEIGHT = .012
_KEYWORD_SKETCH = rb'<Sketch id="25" Name="%s" Dissectable="true">(?P<dims>.*?)</Sketch>'
_KEYWORD_PAD = rb'<Extrusion id="33" Name="%s" Type="Boss-Extrude">(?P<dims>.*?)</Extrusion>'


def keyword_label(name):
    return re.escape(escape(name, {'"': "&quot;"}).encode())


def plate_drivers(features, scalars):
    sketch = features[25]
    origin = sketch.offset + name_shift(sketch)
    pad, hole = features[33].offset, features[34].offset
    located = []
    for identity, first, last in ((26, origin + 1813, origin + 1814), (27, origin + 1954, origin + 1955),
                                  (28, pad, hole)):
        rows = [row for row in scalars if row.object_id == identity and first <= row.offset < last]
        require(len(rows) == 1, "The grid plate no longer has its original dimension drivers")
        located.append(rows[0])
    return located


def normalize_outline(root, dimensions_mm):
    """Compare the full sketch with only the chosen drivers and endpoints variable."""
    lines = root.findall(".//Property[@name='Geometry']//LineSegment")
    require(len(lines) == 4, "Keep the original rectangular plate outline")
    for (name, kind, axis, marker), size_mm in zip(
            (("D1", "7", "X", "width"), ("D2", "8", "Y", "height")), dimensions_mm):
        dimensions = root.findall(f".//Property[@name='Constraints']//Constrain[@Name='{name}']")
        require(len(dimensions) == 1, f"Keep the original plate dimension {name}")
        dimension = dimensions[0]
        require(dimension.get("Type") == kind and dimension.get("IsDriving") == dimension.get("IsActive") == "1"
                and abs(float(dimension.get("Value")) - size_mm) < 1e-7, f"Plate dimension {name} must stay driving")
        dimension.set("Value", marker)
        endpoints = [(line, side) for line in lines for side in ("Start" + axis, "End" + axis)
                     if abs(float(line.get(side)) - size_mm) < 1e-7]
        require(len(endpoints) == 4, "Keep the original rectangular plate outline")
        for line, side in endpoints:
            line.set(side, marker)


def stock_edge_points(graph, axis, span):
    """Remember the outer stock carriers before other edits move or add hole vertices."""
    carriers = {}
    for identity, node in graph.nodes.items():
        if node.kind not in (29, 30, 50):
            continue
        if near(graph.value(node, "pvec")[axis], span):
            carriers[identity] = node.kind
    require(Counter(carriers.values()) == {29: 4, 30: 4, 50: 1},
            "The plate does not have its original outer boundary")
    return carriers


def move_stock_edge(graph, carriers, axis, old, new):
    for identity, kind in carriers.items():
        node = graph.nodes[identity]
        point = list(graph.value(node, "pvec"))
        require(node.kind == kind and near(point[axis], old), "The plate's outer edge carrier changed")
        point[axis] = new
        graph.set_value(node, "pvec", point)


def move_depth(graph, old, new, cut_count, notch_count):
    counts = Counter()
    for node in graph.nodes.values():
        if node.kind not in (29, 30, 31, 50, 51):
            continue
        field = "centre" if node.kind == 31 else "pvec"
        x, y, z = graph.value(node, field)
        if near(z, old):
            if node.kind == 51:
                require(near(graph.value(node, "radius"), .004), "Unexpected cylinder at the plate cap")
            counts[node.kind, False] += 1
            graph.set_value(node, field, [x, y, new])
        elif near(z, old + BOSS_HEIGHT):
            counts[node.kind, True] += 1
            graph.set_value(node, field, [x, y, new + BOSS_HEIGHT])
    # Generated bore walls may use a surface origin on the top cap.
    bore_origins = counts.pop((51, False), 0)
    expected = {(29, False): 4 + 2 * notch_count, (30, False): 8, (31, False): cut_count + 2,
                (50, False): 5, (31, True): 2, (50, True): 2, (51, True): 2}
    require(bore_origins <= cut_count and counts == expected,
            "The native plate and its attached features have unexpected elevation records")

def _rewrite_labels(keywords, pmi, owner, owner_name, dimension, dimension_type, object_id, old, new):
    matches = list(re.finditer(owner % keyword_label(owner_name), keywords, re.DOTALL))
    require(len(matches) == 1, "Expected one original stock keyword entry")
    start, end = matches[0].span("dims")
    dims = keywords[start:end]
    field = re.compile(rb'(<Dimension Name="%s">)([0-9.]+)(</Dimension>)' % dimension)
    fields = list(field.finditer(dims))
    require(len(fields) == 1 and fields[0][2] == displayed(old), "The plate dimension keyword disagrees")
    dims = field.sub(lambda row: row[1] + displayed(new) + row[3], dims)

    caption = dimension + b"@" + owner_name.encode()
    record = (b"\xa7cadText" + caption_string(caption) + MAP_HEAD + short_string(b"Linear")
              + MAP_TAIL + b"\x02" + VALUE)
    owner_tag = (b"\xa7dimText\xa5<DIM>\xa7dimType" + bytes((dimension_type,))
                 + b"\xa8iDString" + short_string(b"<objID=%d>" % object_id))
    require(pmi.count(record) == 1, "Expected the original stock PMI dimension")
    value = pmi.index(record) + len(record)
    require(near(unpack_from(">d", pmi, value)[0], old) and pmi.startswith(owner_tag, value + 8),
            "The stock PMI owner or value changed")
    pack_into(">d", pmi, value, new)
    return keywords[:start] + dims + keywords[end:]


def rewrite_dimensions(streams, changes, *, history_key, keywords_key, lightweight_key, pattern, plane, old, new):
    history = changes[history_key]
    names = read_names(history)
    features = feature_records(names)
    width, height, depth = plate_drivers(features, read_scalars(history, names))
    require(all(near(row.value, size) for row, size in zip((width, height, depth), (old.width, old.height, old.depth))),
            "The plate size differs from the original dimension drivers")
    words, extent_words, lightweight_words = [], [], []
    keywords = changes[keywords_key]
    pmi = bytearray(changes[PMI])
    lightweight_shift = name_shift(features[49])

    if not near(old.width, new.width):
        offsets = [width.offset - 1813 + place for place in _WIDTH_WORDS] + [depth.offset + 31, depth.offset + 55]
        coord = pattern + 7818
        edge, y, z = unpack_from("<3d", history, coord)
        # A native resave with a clipped row may cache a short selected segment.
        require(near(y, 0.) and near(z, 0.) and (near(edge, old.width) or .011 - 1e-10 <= edge <= .015),
                "Unexpected first pattern axis endpoint")
        words.extend((at, old.width, new.width) for at in offsets)
        words.append((coord, edge, new.width))
        extent_words.append((0, old.width, new.width))
        keywords = _rewrite_labels(keywords, pmi, _KEYWORD_SKETCH, features[25].value, b"D1", 0, 10,
                                   old.width, new.width)

    if not near(old.height, new.height):
        offsets = [height.offset - 1954 + place for place in _HEIGHT_WORDS] + [pattern + i for i in (8235, 8251)]
        words.extend((at, old.height, new.height) for at in offsets)
        words.extend((plane + i, sign * old.height / 2, sign * new.height / 2)
                     for i, sign in ((1657, 1), (1681, 1), (1862, -1)))
        extent_words.append((8, old.height, new.height))
        lightweight_words.extend((at, old.height / 2, new.height / 2) for at in (349, 1141, 1535 + lightweight_shift))
        keywords = _rewrite_labels(keywords, pmi, _KEYWORD_SKETCH, features[25].value, b"D2", 0, 11,
                                   old.height, new.height)

    if not near(old.depth, new.depth):
        cut = features[40].offset
        pin = features[56].offset
        pin_data = pin + name_shift(features[56])
        positive = [(depth.offset, (0, 71, 559, 583)), (cut, (-794, -732, -223)),
                    (pattern, (3195, 3219, 6435, 6459)), (pin, (-745, -705, -212)), (pin_data, (1934, 2123))]
        if old.notches() or new.notches():
            offsets = (pattern + 1342, pattern + 4623)
            origins = [unpack_from("<3d", history, at - 16) for at in offsets]
            seed = origins[0]
            # A forward resave can leave both matching seed references at the previous elevation.
            require(seed == origins[1] and seed[:2] == (.015, .015) and isfinite(seed[2]) and seed[2] > 0
                    and all(history[at - 22:at - 16] == bytes.fromhex("0000fffeff00") for at in offsets),
                    "The clipped pattern seed elevations no longer refer to the original hole")
            words.extend((at, seed[2], new.depth) for at in offsets)
        negative = [(depth.offset, (397, 421)), (cut, (-683, -94)), (pattern, (3384, 6624)), (pin, (-656, -83))]
        for sign, groups in ((1, positive), (-1, negative)):
            words.extend((owner + at, sign * old.depth, sign * new.depth) for owner, offsets in groups for at in offsets)
        old_top, new_top = old.depth + BOSS_HEIGHT, new.depth + BOSS_HEIGHT
        words.extend((plane + at, old_top / 2, new_top / 2) for at in (1665, 1689, 1854))
        words.append((pin_data + 1958, old_top, new_top))
        extent_words.append((16, old_top, new_top))
        lightweight_words.extend((at, old_top / 2, new_top / 2) for at in (751, 1149, 1543 + lightweight_shift))
        keywords = _rewrite_labels(keywords, pmi, _KEYWORD_PAD, features[33].value, b"D1", 1, 0,
                                   old.depth, new.depth)

    header = streams["Header2"]
    extent = len(header) - 136
    require(extent >= 28 and header[extent - 28:extent - 24] == b"\x01\0\0\0",
            "The native stock extent header changed")
    changes["Header2"] = set_words(header, [(extent + i + relative, before * scale, after * scale)
                                            for i, before, after in extent_words
                                            for relative, scale in ((-24, .5), (0, 1.))])
    lightweight_words.extend((i + offset, before * scale, after * scale) for i, before, after in extent_words
                             for offset, scale in ((4, .5), (28, 1.)))
    changes[lightweight_key] = set_words(changes[lightweight_key], lightweight_words)
    changes[history_key] = set_words(history, words)
    changes[keywords_key] = keywords
    changes[PMI] = bytes(pmi)
