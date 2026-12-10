# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save qualified chamfer and datum edits on the measured native planar Split."""

from collections import Counter
from hashlib import sha256
import json
from math import pi
from pathlib import Path
import re
from struct import error as StructError, pack, pack_into, unpack_from
from zlib import compress, decompressobj

from .native_archive_cache import DISPLAY, omit_display
from .native_configured_cut_records import tools
from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, short_string
from . import native_split_plane_edit as plane_edit
from .native_straight_weldment_save import near, set_words
from .native_supporting_formats.iso_pipe_profile import require
from .native_weldment_frame_save import displayed
from .part_save_version import read_format
from .sldtree.archive import read_names, read_scalars


MARKER = "FreeWorksNativePlanarSplitChamfer"
HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
KEYWORDS = "swXmlContents/KeyWords"
SIZE_ROW = re.compile(rb'(<Feature id="(?:39|44)" Name="Chamfer-Left" Type="Chamfer">\s*'
                      rb'<Dimension Name="D1">)([0-9.]+)(</Dimension>)')
PMI_HEAD = (b"\xa7cadText" + short_string(b"D1@Chamfer-Left") + MAP_HEAD + short_string(b"Linear")
            + MAP_TAIL + b"\x02" + VALUE)
PMI_TAIL = b"\xa7dimText\xa5<DIM>\xa7dimType\x01\xa8iDString"
PMI_OWNERS = (b"\xa9<objID=0>", b"\xd9D<objID=0><config Name=Default,ID=0>")
STOCK_DEPTH = .020


def history_driver(payload):
    names = read_names(payload)
    owners = [name for name in names if name.value == "Chamfer-Left" and name.object_id in (39, 44)]
    require(len(owners) == 1 and payload[owners[0].offset - 9:owners[0].offset] == b"Chamfer_c",
            "The native Split chamfer owner changed")
    owner = owners[0].offset
    ident = owners[0].object_id
    records = {name.offset: name.value for name in names}
    values = [row for row in read_scalars(payload, names) if row.offset > owner]
    require([(row.offset - owner, row.object_id, records.get(row.name_offset)) for row in values]
            == [(1430, ident - 2, "D1"), (3231, ident - 1, "D2")] and near(values[1].value, pi / 4),
            "Expected the original native chamfer length and 45-degree angle")
    return owner, values[0].value, ident


def resized_partition(payload, codec, xt, old, new):
    end, = unpack_from("<I", payload)
    size, zipped = unpack_from("<II", payload, 20)
    require(payload[4:20] == codec["ZLB_GUID"] and 0 < size < 1024 * 1024
            and end == zipped + 32 and payload[end - 4:end + 4] == bytes(8),
            "The native Split solid partition framing differs")
    decoder = decompressobj()
    raw = decoder.decompress(payload[28:28 + zipped], size + 1)
    require(len(raw) == size and decoder.eof and not decoder.unused_data, "Invalid native Split geometry size")
    graph = codec["decode"](xt, raw)
    require(graph.schema_name == "SCH_3501256_35102_13006" and graph.encode(xt) == raw
            and sum(node.kind == 14 for node in graph.nodes.values()) == 13,
            "The native Split does not contain the measured pair of solids")
    moved = Counter()
    for node in graph.nodes.values():
        if node.kind not in (29, 30, 50):
            continue
        x, y, z = graph.value(node, "pvec")
        if not (near(y, 0) or near(y, .060)):
            continue
        if near(x, old) and near(z, STOCK_DEPTH):
            graph.set_value(node, "pvec", [x + new - old, y, z])
            moved[node.kind, "x"] += 1
        elif near(x, 0) and near(z, STOCK_DEPTH - old):
            graph.set_value(node, "pvec", [x, y, z + old - new])
            moved[node.kind, "z"] += 1
    require(moved == {(29, "x"): 2, (29, "z"): 2, (30, "x"): 3, (30, "z"): 1, (50, "x"): 1},
            "The original chamfer's boundary points and surfaces were ambiguous")
    updated = graph.encode(xt)
    require(len(updated) == size, "The native Split changed its geometry record layout")
    packed = compress(updated, 9)
    return pack("<I", len(packed) + 32) + payload[4:20] + pack("<II", size, len(packed)) + packed + bytes(4) + payload[end:]


def rewrite(data, new, new_datum):
    from .sw2fc import xt

    archive, codec = tools()
    parse = archive["parse_archive"]
    original = parse(data)
    entries = {name: row.expanded for name, row in original.streams.items()}
    require({name for name in entries if name.endswith("-ResolvedFeatures")} == {HISTORY}
            and {name for name in entries if re.fullmatch(r"Contents/Config-\d+-Partition", name)} == {PARTITION},
            "Expected the measured native Split configuration")
    history = entries[HISTORY]
    owner, old, chamfer_id = history_driver(history)
    datum, split, old_datum = plane_edit.datum_records(history, chamfer_id)
    require(0 < old < min(STOCK_DEPTH, old_datum) and 0 < new < min(STOCK_DEPTH, new_datum) and new_datum < .100,
            "The setback and datum must leave two valid parts of the original stock")
    datum_changed = not near(old_datum, new_datum)
    if near(old, new) and not datum_changed:
        return data
    changes = {name: entries[name] for name in (HISTORY, PARTITION, PMI, KEYWORDS)}
    if not near(old, new):
        # Native saves preserve the previous setback cached at relative offset 1747.
        edits = [(owner + index, old, new) for index in (1430, 1989, 2013)]
        edits.extend((owner + index, -old, -new) for index in (1827, 1851))
        edits.extend((owner + index, STOCK_DEPTH - old, STOCK_DEPTH - new) for index in (1477, 1666, 3326, 3419))
        pmi = bytearray(entries[PMI])
        require(pmi.count(PMI_HEAD) == 1, "Expected the native Chamfer-Left PMI driver")
        record = pmi.index(PMI_HEAD) + len(PMI_HEAD)
        require(any(pmi.startswith(PMI_TAIL + ending, record + 8) for ending in PMI_OWNERS)
                and near(unpack_from(">d", pmi, record)[0], old), "The native Chamfer-Left PMI differs from the driver")
        pack_into(">d", pmi, record, new)
        keywords = entries[KEYWORDS]
        rows = list(SIZE_ROW.finditer(keywords))
        require(len(rows) == 1 and rows[0][2] == displayed(old), "Expected one native Chamfer-Left keyword dimension")
        changes.update({
            HISTORY: set_words(history, edits),
            PARTITION: resized_partition(entries[PARTITION], codec, xt, old, new),
            PMI: bytes(pmi),
            KEYWORDS: SIZE_ROW.sub(lambda match: match[1] + displayed(new) + match[3], keywords),
        })
    if datum_changed:
        require(chamfer_id == 44, "Native datum Save As requires the Split layout with a stored cutting surface")
        (changes[HISTORY], changes[plane_edit.LIGHT], changes[PMI], changes[KEYWORDS]) = plane_edit.plane_streams(
            changes[HISTORY], entries[plane_edit.LIGHT], changes[PMI], changes[KEYWORDS], datum, split, old_datum, new_datum)
        changes[PARTITION] = plane_edit.move_partition(changes[PARTITION], codec, xt, old_datum, new_datum)
    rewritten = parse(archive["rewrite_archive"](original, changes, relocate=True))
    result = omit_display(archive, rewritten)
    expected = entries | changes
    expected.pop(DISPLAY, None)
    require({name: row.expanded for name, row in parse(result).streams.items()} == expected
            and near(history_driver(expected[HISTORY])[1], new),
            "The saved native Split chamfer failed byte readback")
    return result


def live_model(doc, body):
    from .native_ujoint_bundle import _model_state
    from .planar_split import PlanarSplit
    import FreeCAD as App

    chamfer = body.Tip
    require(chamfer.TypeId == "PartDesign::Chamfer" and chamfer.Base and len(chamfer.Base[1]) == 1,
            "The original native chamfer must stay linked to one Split edge")
    split = chamfer.Base[0]
    datum = split.Plane
    expected = App.Rotation(App.Vector(0, 0, 1), App.Vector(0, -1, 0), App.Vector(1, 0, 0), "ZXY")
    require(isinstance(split.Proxy, PlanarSplit) and datum.TypeId == "PartDesign::Plane"
            and datum.Placement.Rotation.isSame(expected, 1e-10) and near(datum.Placement.Base.y, 0)
            and near(datum.Placement.Base.z, 0) and near(datum.Placement.Base.x, datum.D1.Value),
            "The Split must stay linked to its original translating datum plane")
    editable = {datum.Name: {"D1", "Placement", "Shape"}, split.Name: {"Shape", "AddSubShape"}}
    return _model_state(doc, shaft=body, editable_properties=editable), chamfer.Size.Value, datum.D1.Value


def remember(doc, body, path):
    try:
        if read_format(path) != 17000 or body.Tip.TypeId != "PartDesign::Chamfer":
            return
        data = Path(path).read_bytes()
        archive, _ = tools()
        history = archive["parse_archive"](data).streams[HISTORY].expanded
        _, native, chamfer_id = history_driver(history)
        _, _, native_datum = plane_edit.datum_records(history, chamfer_id)
        model, setback, datum = live_model(doc, body)
        require(near(native, setback / 1000) and near(native_datum, datum / 1000), "Native Split dimension differs")
    except (AttributeError, KeyError, OSError, StructError, ValueError):
        return
    state = {"sha256": sha256(data).hexdigest(), "model": model}
    doc.Meta = {**doc.Meta, MARKER: json.dumps(state, sort_keys=True)}


def write(doc, body, source, target):
    from .body_transform import matches_body_set
    from .part import exact_bodies, reference_shape
    from .sldtree import read_tree

    stamp = json.loads(doc.Meta[MARKER])
    data = source.read_bytes()
    require(sha256(data).hexdigest() == stamp["sha256"], "The native Split source changed after Open")
    model, size, datum = live_model(doc, body)
    require(model == stamp["model"], "This native Save As supports the original Split datum and chamfer dimensions")
    with target.open("xb") as output:
        output.write(rewrite(data, size / 1000, datum / 1000))
    tree = read_tree(str(target))
    require(tree is not None and tree.get("native_planar_split") and near(tree["features"][-1]["distance"], size)
            and any(near(item.get("native_split_offset", -1), datum) for item in tree["features"])
            and matches_body_set(body.Shape, reference_shape(exact_bodies(str(target), use_bridge=False)), 2),
            "The staged Split part differs from the edited feature history or its two solids")
    require(source.read_bytes() == data, "The native Split source changed during Save As")
