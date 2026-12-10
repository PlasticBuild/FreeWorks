# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the original single-rectangle side-plane Pad in measured native part layouts."""

from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from math import hypot, isfinite
from itertools import product
import re
from struct import error as StructError, pack, pack_into, unpack_from
from zlib import decompressobj, error as ZlibError

from . import native_archive_cache, native_body_position as native, native_equal_square_save
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _EXTRUSIONS, _length_format
from .native_patterned_cut_radius_rollback import GUID, frame
from .native_ujoint_bundle import _model_state
from .part_save_version import format_from_streams
from .sldtree import read_tree
from .sldtree.archive import read_classes, read_names, read_scalars
from .sw2fc import xt

MARKER = "FreeWorksNativeSidePlanePad2021"
STATE = "FreeWorksNativeSidePlanePad2021Fingerprint"
STANDOFF_STATE = "FreeWorksNativeHexStandoffFingerprint"
CAMERA_STATE = "FreeWorksNativeCameraBoardFingerprint"
CAMERA_DIAMETER_STATE = "FreeWorksNativeCameraBoardHoleFingerprint"
CAMERA_PITCH_STATE = "FreeWorksNativeCameraBoardPitchFingerprint"
_PLANES = {
    "Right Plane": (0, "fdd83e947d4ad7508713554652e3f269c4e5a9348ae6b259a87e77fa7d427744"),
    "Top Plane": (1, "e76caaedd71c7550ba6436f00b3b06c18f2707b696ffdaae890d19817356cc04"),
}
_RESAVED_SKETCHES = {
    "Right Plane": (
        "972d5247c3e0254da09ec4273155f3554e6302112143fb43c090045627e94af3",
        "809f40d57a9ec9bc2dd631f3104439668c5088c29c53b0750332cb869ff01332",
    ),
    "Top Plane": (
        "6ce256918f68d94679d3b36cebc5b63df2eb8e9e1cd351d73889db75c0876fae",
        "057cfd5c034af810c11dc466108212e28f14050aed234e5152ca6a1c36843d75",
    ),
}
_SCHEMAS = {
    14000: (b"3201255", b"SCH_3201255_32001_13006"),
    17000: (b"3501256", b"SCH_3501256_35102_13006"),
}
require = native.require


def candidate(tree):
    if not tree or tree.get("errors"):
        return None
    fs = [f for f in tree["features"] if f.get("kind") != "plane"]
    if len(fs) != 2:
        return None
    sk, pad = fs
    parents = sk.get("parents", ())
    if (
        sk.get("name") != ("Sketch2" if sk.get("sketch", {}).get("native_camera_board") else "Sketch1")
        or sk.get("type") != "ProfileFeature"
        or len(parents) != 1
        or parents[0] not in _PLANES
        or pad.get("name") != "Boss-Extrude1"
        or pad.get("type") != "Extrusion"
        or pad.get("operation") != "join"
        or pad.get("parents") != [sk["name"]]
        or pad.get("end") != "blind"
        or any(
            pad.get(k) for k in ("reverse", "draft", "both_directions", "thin", "suppressed", "second_end")
        )
        or sk.get("suppressed")
        or pad.get("start") not in (None, 0)
    ):
        return None
    return parents[0]


def _envelope(axis, depth):
    lo, hi = (
        ([0.0, 0.0, -0.02], [depth, 0.01, 0.0]) if axis == 0 else ([0.0, 0.0, -0.01], [0.02, depth, 0.0])
    )
    mid = [(a + b) / 2 for a, b in zip(lo, hi)]
    return (*mid, *hi, *lo, hypot(*(b - c for b, c in zip(hi, mid))))


def _partition(data, axis, depth, new_depth, ps, version):
    blocks = []
    modeller, schema = _SCHEMAS[version]
    start = 0
    for kind in (b"partition", b"deltas"):
        require(
            len(data) - start >= 36 and data[start + 4 : start + 20] == GUID,
            "Unexpected partition framing",
        )
        (size,) = unpack_from("<I", data, start)
        total, encoded = unpack_from("<II", data, start + 20)
        end = start + size + 4
        require(
            0 < total <= 65536
            and size == encoded + 32
            and end <= len(data)
            and data[end - 8 : end] == bytes(8),
            "Invalid native partition sizes",
        )
        decoder = decompressobj()
        payload = decoder.decompress(data[start + 28 : end - 8], total + 1)
        require(
            len(payload) == total
            and decoder.eof
            and not decoder.unused_data
            and not decoder.unconsumed_tail,
            "Invalid native partition payload",
        )
        desc = b": TRANSMIT FILE (" + kind + b") created by modeller version " + modeller
        prefix = b"PS\0\0" + pack(">H", len(desc)) + desc + pack(">I", len(schema)) + schema
        require(payload.startswith(prefix), "Unsupported Parasolid declaration for this source version")
        blocks.append((start, end, payload))
        start = end
    require(start == len(data), "Unmeasured trailing partition records")
    raw = blocks[0][2]
    graph = ps["decode"](xt, raw)
    require(graph.encode(xt) == raw, "Cannot losslessly decode the source B-rep")
    counts = Counter(node.kind for node in graph.nodes.values())
    require(
        (counts[29], counts[30], counts[50], counts[14], counts[16]) == (8, 12, 6, 6, 12),
        "Expected the six-plane rectangular solid",
    )
    corners = set()
    moved = Counter()
    for node in graph.nodes.values():
        if node.kind not in (29, 30, 50):
            continue
        point = list(graph.value(node, "pvec"))
        if node.kind == 29:
            corners.add(tuple(point))
        require(
            native.near(point[axis], 0.0) or native.near(point[axis], depth), "Unexpected axial coordinate"
        )
        if native.near(point[axis], depth):
            moved[node.kind] += 1
            point[axis] = new_depth
            graph.set_value(node, "pvec", point)
    box = _envelope(axis, depth)
    wanted = set(product(*[(box[6 + i], box[3 + i]) for i in range(3)]))
    require(corners == wanted and moved == {29: 4, 30: 8, 50: 5}, "Solid corners or plane origins differ")
    encoded = graph.encode(xt)
    require(ps["decode"](xt, encoded).encode(xt) == encoded, "Edited Parasolid graph was not lossless")
    return frame(encoded) + data[blocks[1][0] :]


def _history(data, plane, old, new, version, sketch):
    axis, signature = _PLANES[plane]
    classes = dict((name, at) for at, name in read_classes(data))
    owners = {r.value: r for r in read_names(data) if r.object_id is not None}
    sk, pad = owners["Sketch1"], owners["Boss-Extrude1"]
    sketch_bytes = bytearray(data[sk.offset : classes["moExtrusion_c"]])
    if version == 17000:
        signature, expected_sketch = _RESAVED_SKETCHES[plane]
        # The native resaves vary in these five spans across successive edits.
        # Ignore them only for recognition. Preserve them in the output and
        # separately verify the complete decoded sketch, plane, and dimensions.
        require(len(sketch_bytes) == 6660, "Unexpected 2024 sketch record length")
        for offset, size in ((60, 4), (81, 8), (145, 8), (1360, 4), (6644, 4)):
            sketch_bytes[offset : offset + size] = bytes(size)

        def sorted_dimensions(record):
            return sorted(record["dimensions"], key=lambda dimension: dimension["name"])

        semantic = {
            **sketch,
            "dimensions": sorted_dimensions(sketch),
            "sketch": {**sketch["sketch"], "dimensions": sorted_dimensions(sketch["sketch"])},
        }
        encoded = json.dumps(semantic, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        require(
            sha256(encoded).hexdigest() == expected_sketch,
            "Unexpected 2024 sketch geometry or constraints",
        )
    require(
        sk.object_id == 26
        and pad.object_id == 36
        and classes["moExtrusion_c"] < pad.offset
        and sha256(sketch_bytes).hexdigest() == signature,
        "Unmeasured side-plane sketch history",
    )
    fields = [r for r in read_scalars(data, read_names(data), sw_version=version) if r.offset > pad.offset]
    require(
        len(fields) == 1 and fields[0].object_id == 31 and native.near(fields[0].value, old),
        "Wrong Pad driver",
    )
    scalar = fields[0]
    require(
        classes["ParallelPlaneDistanceDim_c"] < scalar.offset < classes["moFromEndSpec_c"],
        "Wrong dimension owner",
    )
    out = bytearray(data)
    for rel in _EXTRUSIONS[plane, False].positive_depth:
        require(
            native.near(unpack_from("<d", data, scalar.offset + rel)[0], old), "Pad depth copies disagree"
        )
        pack_into("<d", out, scalar.offset + rel, new)
    # The default-plane display center is the projection of the stock center on each plane.
    mid = _envelope(axis, old)[:3]
    for plane_name, at, normal in (
        ("Front Plane", 3719, 2),
        ("Top Plane", 4285, 1),
        ("Right Plane", 4855, 0),
    ):
        if version == 17000:
            at += 8
        require(
            owners[plane_name].offset < at < sk.offset and data[at - 3 : at] == b"\xff\xff\0",
            "Reference plane anchor changed",
        )
        projected = tuple(0.0 if i == normal else v for i, v in enumerate(mid))
        require(
            all(native.near(x, y) for x, y in zip(unpack_from("<3d", data, at), projected)),
            "Wrong reference plane center",
        )
        if axis != normal:
            pack_into("<d", out, at + 8 * axis, new / 2)
    # SOLIDWORKS preserves these selection-time boxes when editing the Pad's
    # length. Qualify their common saved size and leave their bytes alone.
    name = "moBBoxCenterData_c"
    first = classes[name] + 6 + len(name)
    (half,) = unpack_from("<d", data, first + 20)
    require(0 < half <= 0.5, "Invalid Pad selection bounding box depth")
    local = (1, 0.01, 0.005, half, hypot(0.02, 0.01, 2 * half), 0, 0)
    for at in (first, first + 226):
        seen = unpack_from("<I4d2I", data, at)
        require(all(native.near(a, b) for a, b in zip(seen, local)), "Pad selection bounding box changed")
    return bytes(out)


def changes(archive, plane, depth, new, sketch):
    axis, _ = _PLANES[plane]
    require(
        isfinite(depth) and isfinite(new) and 0 < depth <= 1 and 0 < new <= 1,
        "Depth outside measured units",
    )
    ss = {k: v.expanded for k, v in archive.streams.items()}
    version = format_from_streams(ss)
    if sketch.get("sketch", {}).get("native_camera_board"):
        from . import native_camera_pad_records
        return native_camera_pad_records.changes(ss, plane, depth, new, sketch["sketch"], version)
    if sketch.get("sketch", {}).get("native_hex_pattern"):
        from . import native_standoff_records
        return native_standoff_records.changes(ss, plane, depth, new, sketch["sketch"], version)
    if version == 11000 or (version == 17000 and native_equal_square_save.candidate(sketch)):
        from . import native_rect_pad_2018
        return native_rect_pad_2018.changes(ss, plane, depth, new, sketch, version=version)
    require(
        version in _SCHEMAS
        and sum(k.endswith("-ResolvedFeatures") for k in ss) == 1
        and (version == 17000) == (PMI in ss),
        "Expected a measured single-configuration 2021 or 2024 native part",
    )
    require(ss["Header2"] == ss[native.HEADER], "The two model headers differ")
    oldbox, newbox = _envelope(axis, depth), _envelope(axis, new)
    head = ss[native.HEADER]
    head = native.write_bounds(head, [len(head) - (160 if version == 17000 else 124)], oldbox, newbox)
    config_classes = read_classes(ss[native.CONFIG])
    pos = [at + 52 for at, name in config_classes if name == "moTransRefPlaneData_c"]
    index = ss[native.KEYWORDS]
    pattern = rb'(<Extrusion id="36" Name="Boss-Extrude1" Type="Boss-Extrude"><Dimension Name="D1">)([0-9.]+)(</Dimension></Extrusion>)'
    hits = list(re.finditer(pattern, index))
    unit, places = _length_format(ss[native.CONFIG], config_classes)
    quantum = Decimal(1).scaleb(-places)
    require(
        len(hits) == 1 and abs(float(hits[0][2]) - depth / unit) <= float(quantum) / 2 + 1e-12,
        "Wrong native keyword depth",
    )
    a, b = hits[0].span(2)
    rounded = Decimal(str(new / unit)).quantize(quantum, rounding=ROUND_HALF_UP)
    updates = {
        native.HISTORY: _history(ss[native.HISTORY], plane, depth, new, version, sketch),
        native.PARTITION: _partition(ss[native.PARTITION], axis, depth, new, native.codecs()[1], version),
        native.CONFIG: native.write_bounds(ss[native.CONFIG], pos, oldbox, newbox),
        native.LIGHTWEIGHT: native.write_bounds(ss[native.LIGHTWEIGHT], [4], oldbox, newbox),
        native.HEADER: head,
        "Header2": head,
        native.KEYWORDS: index[:a] + format(rounded.normalize(), "f").encode("ascii") + index[b:],
    }
    if version == 17000:
        pmi = bytearray(ss[PMI])
        at = caption_offset(
            pmi,
            b"D1@Boss-Extrude1",
            b"<DIM>",
            dimension_type=1,
            object_id=14 if plane == "Right Plane" else 0,
        )
        require(
            native.near(unpack_from(">d", pmi, at)[0], depth), "Unexpected native Pad annotation value"
        )
        pack_into(">d", pmi, at, new)
        updates[PMI] = bytes(pmi)
    return updates


def mark(doc, body, path, tree):
    plane = candidate(tree)
    if not plane:
        return
    try:
        raw = native.read_source(path)
        arc = native.codecs()[0]["parse_archive"](raw)
        old = tree["features"][-1]["depth"] * 0.001
        changes(arc, plane, old, old, tree["features"][-2])
        require(native.near(body.Tip.Length.Value * 0.001, old), "Wrong imported Pad length")
        square_state = None
        if native_equal_square_save.candidate(tree["features"][-2]):
            square_state = state(doc, body, square=True)
    except (KeyError, IndexError, TypeError, ValueError, OSError, StructError, ZlibError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(raw).hexdigest(), STATE: state(doc, body)}
    if square_state is not None:
        doc.Meta = {**doc.Meta, native_equal_square_save.MARKER: square_state}
    if tree["features"][-2].get("sketch", {}).get("native_hex_pattern"):
        doc.Meta = {**doc.Meta, STANDOFF_STATE: state(doc, body, standoff=True)}
    if tree["features"][-2].get("sketch", {}).get("native_camera_board"):
        doc.Meta = {**doc.Meta, CAMERA_STATE: state(doc, body, camera=True),
                    CAMERA_DIAMETER_STATE: state(doc,body,camera=True,camera_diameter=True),
                    CAMERA_PITCH_STATE: state(doc,body,camera=True,camera_pitch=True)}


def state(doc, body, *, square=False, standoff=False, camera=False, camera_diameter=False, camera_pitch=False, project_axes=True):
    pad = body.Tip
    require(
        pad.TypeId == "PartDesign::Pad" and pad.Profile[0].TypeId == "Sketcher::SketchObject",
        "Missing original Pad",
    )
    allowed = {
        body.Name: {"Shape"},
        pad.Name: {"Length", "Shape", "AddSubShape"},
        pad.Profile[0].Name: {"Shape"},
    }
    # FreeCAD regenerates each datum's display face on FCStd restore. Its
    # placement, attachment, support and size remain in the fingerprint.
    allowed.update((item.Name, {"Shape"}) for item in doc.Objects if item.TypeId == "PartDesign::Plane")
    normalizers = None
    omitted = ()
    if square or standoff or camera:
        sketch = pad.Profile[0]
        normalizers = {sketch.Name: native_equal_square_save.projection(sketch)} if square else {}
        if standoff or camera:
            from .native_standoff_records import restored_polygon, restored_pad_direction
            normalizers[pad.Name] = restored_pad_direction
            if standoff:
                normalizers[sketch.Name] = restored_polygon
            if camera_pitch:
                from .native_camera_pitch import projection
                normalizers[sketch.Name] = projection(sketch)
            elif camera_diameter:
                from .native_camera_hole_diameter import projection
                normalizers[sketch.Name] = projection(sketch)
        if project_axes:
            from .native_grid_restored_rows import restored_display_rows
            from .native_pattern_mirror_save import _default_tree_rows, _origin_axis
            omitted = (*_default_tree_rows(doc, body), *restored_display_rows(doc, body))
            for axis in body.Origin.OriginFeatures:
                if axis.TypeId == "App::Line" and axis.Role in ("X_Axis", "Y_Axis", "Z_Axis"):
                    normalizers[axis.Name] = _origin_axis
    return _model_state(doc, editable_properties=allowed, stable_body_link=True, stable_planar_attacher=True,
                        property_normalizers=normalizers, omitted_objects=omitted)


def write(doc, body, path, target, same_solid):
    raw = native.read_source(path)
    square = native_equal_square_save.MARKER in doc.Meta
    standoff = STANDOFF_STATE in doc.Meta
    camera = CAMERA_STATE in doc.Meta
    fingerprint = native_equal_square_save.MARKER if square else STANDOFF_STATE if standoff else CAMERA_STATE if camera else STATE
    expected = doc.Meta[fingerprint]
    same_state = state(doc, body, square=square, standoff=standoff, camera=camera) == expected
    editable_diameter = camera and CAMERA_DIAMETER_STATE in doc.Meta
    if editable_diameter and not same_state:
        same_state = state(doc,body,camera=True,camera_diameter=True) == doc.Meta[CAMERA_DIAMETER_STATE]
    editable_pitch = camera and CAMERA_PITCH_STATE in doc.Meta
    if editable_pitch and not same_state:
        same_state = state(doc,body,camera=True,camera_pitch=True) == doc.Meta[CAMERA_PITCH_STATE]
    if square and not same_state:
        # Early FCStd saves included the three original axes' raw visibility.
        same_state = state(doc, body, square=True, project_axes=False) == expected
    require(
        sha256(raw).hexdigest() == doc.Meta[MARKER] and same_state,
        "Only the square's original side and Pad depth may be changed" if square else
        "Only the original hexagonal standoff Pad length may be changed" if standoff else
        "The camera-board Pad thickness, D6 diameter and D3/D4 hole spacing are the supported edits" if editable_pitch else
        "The camera-board Pad thickness and D6 hole diameter are the supported edits" if editable_diameter else
        "Only the original camera-board Pad thickness may be changed" if camera else
        "Only the original rectangular Pad depth may be changed",
    )
    tree = read_tree(str(path))
    plane = candidate(tree)
    require(plane in _PLANES, "Source plane or sketch changed")
    old = tree["features"][-1]["depth"] * 0.001
    new = body.Tip.Length.Value * 0.001
    codec = native.codecs()[0]
    archive = codec["parse_archive"](raw)
    side_changes = False
    diameter_change = False
    pitch_change = False
    if editable_diameter:
        sketch = tree["features"][-2]["sketch"]
        diameter = body.Tip.Profile[0].getDatum("D6").Value/1000
        diameter_change = not native.near(diameter,sketch["native_camera_board"][-1]/1000)
        requested = list(sketch["native_camera_board"])
        if diameter_change:
            requested[5] = diameter*1000
        if editable_pitch:
            for i in (2,3):
                value = body.Tip.Profile[0].getDatum(f"D{i+1}").Value
                if not native.near(value/1000,requested[i]/1000):
                    pitch_change = True
                    requested[i] = value
    if square:
        from . import native_rect_pad_2018
        sketch = tree["features"][-2]
        side = native_equal_square_save.live_side(body.Tip.Profile[0]) * .001
        side_changes = not native.near(native_rect_pad_2018._square(sketch), side)
    if native.near(new, old) and not (side_changes or diameter_change or pitch_change):
        output = raw
    else:
        if pitch_change:
            from . import native_camera_pitch
            streams = {k: member.expanded for k,member in archive.streams.items()}
            updates = native_camera_pitch.changes(streams,plane,old,new,sketch,
                                                   format_from_streams(streams),requested)
        elif diameter_change:
            from . import native_camera_hole_diameter
            streams = {k: member.expanded for k,member in archive.streams.items()}
            updates = native_camera_hole_diameter.changes(streams,plane,old,new,sketch,
                                                          format_from_streams(streams),diameter)
        elif side_changes:
            streams = {k: member.expanded for k, member in archive.streams.items()}
            version = format_from_streams(streams)
            require(version in (11000, 17000), "Unqualified native year for a square-side change")
            updates = native_rect_pad_2018.changes(streams, plane, old, new, sketch, new_side=side, version=version)
        else:
            updates = changes(archive, plane, old, new, tree["features"][-2])
        rebuilt = codec["rewrite_archive"](archive, updates, relocate=True)
        output = native_archive_cache.omit_display(codec, codec["parse_archive"](rebuilt))
    with target.open("xb") as out:
        out.write(output)
    check = read_tree(str(target))
    if pitch_change:
        from .native_camera_pitch import _points
        recovered = check["features"][-2]
        saved = recovered["sketch"]
        points = _points(requested)
        original_drivers = [(d["name"],d["native_parameter_id"]) for d in tree["features"][-2]["dimensions"]]
        recovered_sketch = (check["features"][:-2]==tree["features"][:-2] and len(saved["segments"])==14
            and len(saved.get("native_camera_board",()))==6
            and all(native.near(a,b) for a,b in zip(requested,saved["native_camera_board"]))
            and saved["segments"][1:5]==sketch["segments"][1:5]
            and all(abs(seg["radius"]*2-requested[5])<1e-8
                    and all(abs(a-b)<1e-8 for a,b in zip(seg["center"][:2],points[n]))
                    for seg,n in zip(saved["segments"][10:],(4,8,5,7)))
            and [(d["name"],d["native_parameter_id"]) for d in recovered["dimensions"]]==original_drivers)
    elif diameter_change:
        recovered = check["features"][-2]
        saved = recovered["sketch"]
        expected = [*sketch["native_camera_board"][:-1],diameter*1000]
        recovered_sketch = (check["features"][:-2]==tree["features"][:-2]
            and len(saved.get("native_camera_board",()))==6
            and all(native.near(a,b) for a,b in zip(expected,saved["native_camera_board"]))
            and saved["segments"][:10]==sketch["segments"][:10]
            and [(v["center"],v["index"]) for v in saved["segments"][10:]] ==
                [(v["center"],v["index"]) for v in sketch["segments"][10:]]
            and [(d["name"],d["native_parameter_id"]) for d in recovered["dimensions"]] ==
                [(d["name"],d["native_parameter_id"]) for d in tree["features"][-2]["dimensions"]])
    elif side_changes:
        saved = check["features"][-2]
        recovered_sketch = (native_equal_square_save.candidate(saved)
                            and native.near(native_rect_pad_2018._square(saved), side)
                            and saved["sketch"]["rectangle_anchor"] == sketch["sketch"]["rectangle_anchor"]
                            and saved["sketch"]["rectangle_equal_edges"] == sketch["sketch"]["rectangle_equal_edges"]
                            and saved["dimensions"][0]["edge_points"] == sketch["dimensions"][0]["edge_points"]
                            and check["features"][:-2] == tree["features"][:-2])
    else:
        recovered_sketch = check["features"][:-1] == tree["features"][:-1]
    require(
        candidate(check) == plane
        and recovered_sketch
        and native.near(check["features"][-1]["depth"] * 0.001, new)
        and same_solid(body, target),
        "The edited native sketch, Pad or exact solid did not recover",
    )
    require(native.read_source(path) == raw, "Source changed during export")
    return sha256(output).hexdigest()
