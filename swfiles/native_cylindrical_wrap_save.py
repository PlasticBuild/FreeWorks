# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the original depth of a measured native analytical cylinder Wrap."""

from collections import Counter
from hashlib import sha256
import json
from math import hypot, isfinite
from pathlib import Path
import re
from struct import error as StructError, pack_into, unpack_from

from .native_archive_cache import DISPLAY, omit_display
from .native_configured_cut_records import tools
from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, short_string
from .native_patterned_cut_radius_rollback import frame, frames
from .native_straight_weldment_save import near, set_words
from .native_supporting_formats.iso_pipe_profile import require
from .native_weldment_frame_save import displayed
from .part_save_version import read_format
from .sldtree.archive import read_names, read_scalars
from .sldtree.cylindrical_wrap import MODELS


MARKER = "FreeWorksNativeCylindricalWrap"
HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
KEYWORDS = "swXmlContents/KeyWords"
PMI_HEAD = (b"\xa7cadText" + short_string(b"D1@Wrap-Label") + MAP_HEAD + short_string(b"Linear")
            + MAP_TAIL + b"\x02" + VALUE)
PMI_TAIL = b"\xa7dimText\xa5<DIM>\xa7dimType\x01\xa8iDString\xa9<objID=0>"
XML_DEPTH = re.compile(rb'(<Feature id="35" Name="Wrap-Label" Type="Wrap">\s*'
                       rb'<Dimension Name="D1">)([0-9.]+)(</Dimension>\s*'
                       rb'<Dimension Name="D1">)([0-9.]+)(</Dimension>)')
RADIUS = .020


def read_driver(payload):
    names = read_names(payload)
    owners = [row for row in names if row.object_id == 35 and row.value == "Wrap-Label"]
    require(len(owners) == 1 and payload[owners[0].offset - 10:owners[0].offset] == b"moEmboss_c",
            "The original Wrap feature owner changed")
    owner = owners[0].offset
    scalars = [row for row in read_scalars(payload, names) if row.offset > owner]
    require(len(scalars) == 1 and scalars[0].offset == owner + 1154 and scalars[0].object_id == 36,
            "Expected the measured native Wrap depth dimension")
    depth, mode, pull = unpack_from("<dII", payload, owner + 410)
    require(mode in MODELS.values() and pull == 0 and 0 < depth < RADIUS and near(depth, scalars[0].value),
            "The native Wrap type or active depth differs")
    return owner, depth, mode


def retarget_partition(payload, codec, xt, old_radius, new_radius):
    packed = frames(payload, variable=True)
    require(len(packed) == 2, "Expected the measured Wrap solid and rollback graph")
    primary = packed[0][2]
    graph = codec["decode"](xt, primary)
    require(graph.schema_name == "SCH_3501256_35102_13006" and graph.encode(xt) == primary
            and sum(node.kind == 14 for node in graph.nodes.values()) == 8,
            "Expected the original eight-face analytical Wrap")
    updated = Counter()
    for node in graph.nodes.values():
        if node.kind in (29, 30):
            x, y, z = graph.value(node, "pvec")
            if near(hypot(x, y), old_radius):
                allowed_z = (.025, .035) if node.kind == 29 else (.060,)
                require(x > 0 and any(near(z, value) for value in allowed_z) and near(abs(y / x), .10033467208545055),
                        "The native Wrap has different rectangular boundaries")
                scale = new_radius / old_radius
                graph.set_value(node, "pvec", [x * scale, y * scale, z])
                updated[node.kind] += 1
        elif node.kind in (31, 51) and near(graph.value(node, "radius"), old_radius):
            expected = (.025, .035) if node.kind == 31 else (.060,)
            x, y, z = graph.value(node, "centre" if node.kind == 31 else "pvec")
            require(near(x, 0.) and near(y, 0.) and any(near(z, value) for value in expected),
                    "The native Wrap arcs and facing cylinder lost their axes")
            graph.set_value(node, "radius", new_radius)
            updated[node.kind] += 1
    require(updated == {29: 4, 30: 2, 31: 2, 51: 1}, "The native Wrap result boundary is ambiguous")
    return frame(graph.encode(xt)) + payload[packed[0][1]:]


def rewrite(data, new):
    from .sw2fc import xt

    archive, codec = tools()
    parse = archive["parse_archive"]
    original = parse(data)
    streams = {name: row.expanded for name, row in original.streams.items()}
    require({name for name in streams if name.endswith("-ResolvedFeatures")} == {HISTORY}
            and {name for name in streams if re.fullmatch(r"Contents/Config-\d+-Partition", name)} == {PARTITION},
            "Expected the measured single-configuration Wrap")
    history = streams[HISTORY]
    owner, old, mode = read_driver(history)
    require(isfinite(new) and 0 < new < RADIUS, "Choose a positive Wrap depth smaller than the stock radius")
    if near(old, new):
        return data
    direction = -1 if mode == 1 else 1
    old_radius, new_radius = RADIUS + direction * old, RADIUS + direction * new
    # Native edits preserve the original depth cached at relative offset 1471.
    edits = [(owner + i, old, new) for i in (410, 1154, 1543, 1567, 1713, 1737)]
    if mode == 1:
        edits.extend(((owner + 1185, old_radius, new_radius), (owner + 1382, -old_radius, -new_radius)))
    pmi = bytearray(streams[PMI])
    require(pmi.count(PMI_HEAD) == 1, "Expected one native Wrap PMI depth")
    offset = pmi.index(PMI_HEAD) + len(PMI_HEAD)
    require(pmi.startswith(PMI_TAIL, offset + 8) and near(unpack_from(">d", pmi, offset)[0], old),
            "The native Wrap PMI differs from the original depth")
    pack_into(">d", pmi, offset, new)
    keywords = streams[KEYWORDS]
    rows = list(XML_DEPTH.finditer(keywords))
    require(len(rows) == 1, "Expected one native Wrap keyword entry")
    row, = rows
    old_label, new_label = displayed(old), displayed(new)
    # A native Emboss thickness edit writes the two D1 entries in reverse order.
    if mode == 0 and row[2] == old_label and row[4] == b"20" and old_label != b"20":
        depth_group = 2
    else:
        require(row[2] == b"20" and row[4] == old_label, "Expected the native Wrap thickness keyword")
        depth_group = 4
    begin, end = row.span(depth_group)
    changes = {
        HISTORY: set_words(history, edits),
        PARTITION: retarget_partition(streams[PARTITION], codec, xt, old_radius, new_radius),
        PMI: bytes(pmi),
        KEYWORDS: keywords[:begin] + new_label + keywords[end:],
    }
    rewritten = parse(archive["rewrite_archive"](original, changes, relocate=True))
    result = omit_display(archive, rewritten)
    expected = streams | changes
    expected.pop(DISPLAY, None)
    require({name: row.expanded for name, row in parse(result).streams.items()} == expected
            and read_driver(expected[HISTORY])[1:] == (new, mode), "The native Wrap failed archive readback")
    return result


def live_model(doc, body):
    from .native_ujoint_bundle import _model_state

    tip = body.Tip
    require(tip.SWStyleKind == "Wrap" and str(tip.WrapMethod) == "Analytical" and not tip.Reverse,
            "The native Wrap requires its original analytical direction and face")
    permitted = {tip.Name: {"Shape", "AddSubShape", "Thickness"}}
    return _model_state(doc, editable_properties=permitted), tip.Thickness.Value, MODELS[str(tip.WrapType)]


def remember(doc, body, path):
    try:
        if read_format(path) != 17000:
            return
        data = Path(path).read_bytes()
        archive, _ = tools()
        native = archive["parse_archive"](data).streams[HISTORY].expanded
        _, old, mode = read_driver(native)
        stamp, depth, chosen = live_model(doc, body)
        require(chosen == mode and near(depth / 1000, old), "The editable Wrap differs from its stored settings")
    except (AttributeError, KeyError, OSError, StructError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: json.dumps({"sha256": sha256(data).hexdigest(), "model": stamp}, sort_keys=True)}


def write(doc, body, source, target):
    from .body_transform import matches_solid
    from .part import exact_bodies, reference_shape
    from .sldtree import read_tree

    stamp = json.loads(doc.Meta[MARKER])
    data = source.read_bytes()
    require(sha256(data).hexdigest() == stamp["sha256"], "The native Wrap source changed after Open")
    model, depth, mode = live_model(doc, body)
    require(model == stamp["model"], "Native Wrap Save As supports only the measured thickness edit")
    with target.open("xb") as output:
        output.write(rewrite(data, depth / 1000))
    tree = read_tree(str(target))
    require(tree and tree.get("native_cylindrical_wrap") and MODELS[tree["features"][-1]["wrap_type"]] == mode
            and near(tree["features"][-1]["thickness"], depth)
            and matches_solid(body.Shape, reference_shape(exact_bodies(str(target), use_bridge=False))),
            "The staged native Wrap disagrees with the edited feature or its solid")
    require(source.read_bytes() == data, "The native Wrap source changed during Save As")
