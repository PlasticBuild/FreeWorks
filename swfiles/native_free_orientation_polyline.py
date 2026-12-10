# SPDX-License-Identifier: LGPL-2.1-or-later
"""Standalone three-line sketch with two shared vertices and no orientation or dimension records."""
from hashlib import sha256
from math import dist, isfinite
import re
from struct import pack_into, unpack_from

from .native_body_position import HISTORY, PARTITION, codecs, require
from .native_counterbore_pmi import PMI
from .native_loose_polyline import _DISPLAY, _EMPTY, _LINE_STYLE, _geometry_caches, _write
from .native_loose_principal_planes import source_plane
from .native_obround_thumbnails import omit_stale_thumbnails
from .native_loose_display_defaults import prepare_empty_sketch_views
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


_FIRST = "49d5d3dc21830400e899310d65bdffb8e78a58cbed504f95603889725c627875"
_RESAVED = "7a416b948e16e764218961442e5611b216cf99c52bebc54d1847066a5963f2ca"
# A cold native edit also produced this exact resaved feature header. Its
# only difference from _RESAVED is the double at byte 61 (0.016 instead
# of zero). Preserve that field verbatim, including on subsequent edits.
_RESAVED_HEADER_016 = "67f13f2e862ab97827f2ddf13c59ee9c9e72763f56b0b6ccee70555fd42f81e9"
_ALIASES = ((157, 0x80a3), (427, 0x80b0), (439, 0x80b0), (589, 0x80b0),
            (601, 0x80b0), (751, 0x80b0), (1155, 0x804e), (1329, 0x804e), (1394, 0x80a9))


def join_constraints(sketch):
    """Check the two FreeCAD endpoint constraints corresponding to the native shared points."""
    expected = {("Coincident", 0, 2, 1, 1, ""), ("Coincident", 1, 2, 2, 1, "")}
    current = {(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Name) for c in sketch.Constraints}
    require(sketch.ConstraintCount == 2 and current == expected
            and all(sketch.getActive(i) and not sketch.getVirtualSpace(i) for i in (0,1)),
            "Keep the two original coincident joins and no driving constraints")


def _profile(history, label, stamps):
    names = read_names(history)
    owners = {n.value:n for n in names if n.object_id is not None}
    owner = owners.get(label)
    require(owner is not None and owner.object_id == 26
            and owner.offset == max(n.offset for n in owners.values())
            and (owner.offset - 24, "moProfileFeature_c") in read_classes(history)
            and not read_scalars(history, names, sw_version=17000) and source_plane(history) == "XY_Plane",
            "Expected the unconsumed undimensioned sketch on the native Front Plane")
    source = history[owner.offset:]
    encoded = label.encode("utf-16le")
    name_end = 6 + len(encoded)
    require(len(source) == name_end + 1563 and source[2:5] == bytes.fromhex("fffeff")
            and source[5] == len(encoded)//2 and source[6:name_end] == encoded,
            "Expected the source feature without a native line relation")
    tables = _record_lists(source)
    require(len(tables) == 1 and len(tables[0].curves) == 3 and len(tables[0].points) == 4,
            "Expected three native lines on four points")
    fields = []
    normalized = bytearray(source[name_end:])
    for index, curve in enumerate(tables[0].curves):
        field = _curve_fields(source, curve)
        require(field is not None and unpack_from("<HH",source,field) == (index,index+1),
                "The original endpoint IDs or chain order changed")
    for point in tables[0].points:
        field = _record_fields(source, point)
        require(field is not None and unpack_from("<H",source,field)[0] == 0x1e,
                "Expected the original two-dimensional point")
        fields.append(owner.offset + field + 2)
        pos = field + 2 - name_end
        normalized[pos:pos+16] = bytes(16)
    # Two independently saved examples use these same linked MFC class
    # aliases, separated by two allocator slots. Every alias must correspond.
    delta = unpack_from("<H",normalized,_ALIASES[0][0])[0] - _ALIASES[0][1]
    require(delta in (0,2), "Unexpected native line alias group")
    for offset, reference in _ALIASES:
        require(unpack_from("<H",normalized,offset)[0] == reference+delta, "A sketch alias is out of sequence")
        pack_into("<H",normalized,offset,reference)
    update = unpack_from("<I",normalized,40)[0]
    generation = unpack_from("<I",normalized,1543)[0]
    entity_stamp = unpack_from("<I",normalized,1293)[0]
    require(len(stamps) == 12 and unpack_from("<II",stamps,4) == (update+1,101)
            and 101 <= generation <= update and entity_stamp >= 4
            and (entity_stamp % 2 == 0 or entity_stamp == 5),
            "The global and local free-sketch revisions disagree")
    for offset,size in ((40,4),(125,8),(1293,4),(1543,4)):
        normalized[offset:offset+size] = bytes(size)
    require(sha256(normalized).hexdigest() in (_FIRST,_RESAVED,_RESAVED_HEADER_016),
            "Unsupported relation, ownership or revision in the free sketch")
    return owners, fields, tuple(unpack_from("<2d",history,p) for p in fields)


def annotate_shared_joins(tree, streams):
    """Restore the two shared endpoints after verifying the native sketch has no relations."""
    features = tree["features"]
    if len(features) != 4 or [f["type"] for f in features] != ["RefPlane"]*3 + ["ProfileFeature"]:
        return
    feature = features[-1]
    sketch = feature.get("sketch")
    if (not sketch or feature.get("suppressed") or feature.get("parents") != ["Front Plane"]
            or sketch.get("relations") or sketch.get("dimensions") or PMI in streams
            or sha256(streams.get(PARTITION, b"")).hexdigest() != _EMPTY):
        return
    segments = sketch["segments"]
    if len(segments) != 3 or any(s.get("kind") != "line" or s.get("construction") for s in segments):
        return
    try:
        _, _, points = _profile(streams.get(HISTORY, b""), feature["name"], streams.get("ModelStamps", b""))
    except ValueError:
        return
    coords = [(x * 1000, y * 1000, 0.) for x, y in points]
    if any(tuple(segment["start"]) != start or tuple(segment["end"]) != end
           for segment, start, end in zip(segments, coords[:-1], coords[1:], strict=True)):
        return
    indices = [s["index"] for s in segments]
    if len(set(indices)) == 3:
        sketch["native_shared_line_joins"] = list(zip(indices, indices[1:]))


def geometry_changes(streams, *, points_mm, sketch_name):
    require(sum(k.endswith("-ResolvedFeatures") for k in streams) == 1 and PMI not in streams
            and sha256(streams[PARTITION]).hexdigest() == _EMPTY,
            "Expected one undimensioned sketch and zero material")
    history = bytearray(streams[HISTORY])
    owners, fields, before = _profile(history, sketch_name, streams["ModelStamps"])
    target = tuple(tuple(component/1000 for component in point) for point in points_mm)
    require(len(target) == 4 and all(len(point) == 2 and all(map(isfinite,point)) for point in target)
            and all(dist(p,q) > 1e-9 for i,p in enumerate(target) for q in target[i+1:]),
            "Keep four distinct finite points in the open sketch")
    for field,p,q in zip(fields,before,target,strict=True):
        _write(history,field,p,q)
    display = bytearray(streams[_DISPLAY])
    entries = [m.end() for m in re.finditer(re.escape(_LINE_STYLE),display)]
    require(len(entries)==3 and entries[1]-entries[0]==entries[2]-entries[1]==107,
            "Expected three native line display primitives")
    for i,start in enumerate(entries):
        for j in (0,1):
            _write(display,start+24*j,(*before[i+j],0.),(*target[i+j],0.))
    prepared,views = prepare_empty_sketch_views(streams,owners,display)
    changes = _geometry_caches(prepared,history,owners,display,before,target,source_views=views)
    if before == target:
        return {}
    return changes


def rewrite_archive(original, *, points_mm, sketch_name):
    codec, _ = codecs()
    archive = codec["parse_archive"](original)
    streams = {k:v.expanded for k,v in archive.streams.items()}
    changes = geometry_changes(streams,points_mm=points_mm,sketch_name=sketch_name)
    if not changes:
        return original
    updated = codec["rewrite_archive"](archive,changes,relocate=True)
    return omit_stale_thumbnails(codec,codec["parse_archive"](updated))

