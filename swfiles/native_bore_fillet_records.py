# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native constant-radius fillet at either end of a Loft's circular Cut."""

from math import hypot, isfinite
import re
from struct import pack_into, unpack_from

from . import native_bored_loft_records as bored, native_loft_bounds as bounds, native_loft_records as loft
from .native_archive_cache import omit_display
from .native_counterbore_pmi import caption_offset
from .native_patterned_cut_fillet_records import declare
from .sldtree.archive import read_names, read_scalars


PMI = "Contents/PMISemanticDataDB"
FILLET_LABEL = re.compile(rb'(<Feature id="[0-9]+" Name="Fillet1" Type="Fillet"><Dimension Name="D1">R)'
                          rb'([0-9]+(?:\.[0-9]+)?)(</Dimension></Feature>)')


def check_fit(size, bore, radius, *, upper=True):
    loft.require(isfinite(radius) and 0. < radius < size.height,
                 "Choose a fillet radius that fits the selected bore rim")
    bored.check_fit(size, bore)
    if upper:
        bored.check_fit(size, (*bore[:2], bore[2] + radius))
    else:
        loft.require(hypot(*bore[:2]) + bore[2] + radius + 1e-7 < size.lower,
                     "Keep the fillet inside the larger Loft circle")


def rim_dimensions(graph, edit, old, new, bore, target, fillet):
    plain = frozenset(("PLANE", "CYLINDER"))
    bottom = (plain, 0., bore[2], 0., target[2])
    if fillet is None:
        return bottom, (plain, old.height, bore[2], new.height, target[2])
    former, radius, upper = fillet
    torus, = (node for node in graph.nodes.values() if node.name == "TORUS")
    owner = graph[torus["owner"]]
    point = (*bore[:2], old.height - former if upper else former)
    loft.require(owner.name == "FACE" and owner["surface"] == torus.index
                 and torus["axis"] == [0., 0., 1.]
                 and all(loft.near(a, b) for a, b in zip(torus["centre"], point, strict=True))
                 and loft.near(torus["minor_radius"], former) and loft.near(torus["major_radius"], bore[2] + former),
                 "The fillet torus does not match the original circular Cut")
    tangent = new.height - radius if upper else radius
    edit(torus.index, "centre", [*target[:2], tangent])
    edit(torus.index, "minor_radius", radius)
    edit(torus.index, "major_radius", target[2] + radius)
    plain_end = bottom if upper else (plain, old.height, bore[2], new.height, target[2])
    return (plain_end, (frozenset(("CYLINDER", "TORUS")), point[2], bore[2], tangent, target[2]),
            (frozenset(("PLANE", "TORUS")), old.height if upper else 0., bore[2] + former,
             new.height if upper else 0., target[2] + radius))


def _fillet_driver(raw, expected, *, release=17000):
    names = read_names(raw)
    owner, = (row for row in names if row.value == "Fillet1" and row.object_id is not None)
    drive, = (row for row in read_scalars(raw, names, sw_version=release)
              if row.offset > owner.offset and row.object_id == owner.object_id - 1)
    start = drive.offset
    body_offsets = (1511, 1535) if release == 17000 else (1503, 1527)
    tail_length = {15000: 2214, 16000: 2218, 17000: 2234}[release]
    loft.require(raw.startswith(declare("Fillet_c"), owner.offset-14)
                 and raw.startswith(declare("ThreeDRadiusDim_c"), start-61)
                 and start-drive.name_offset == 32 and start-owner.offset in body_offsets
                 and len(raw)-start == tail_length and loft.near(drive.value, expected),
                 "The native Fillet1 radius record could not be bound")
    return start


def _values(size, bore, fillet, upper, release):
    x, y, r = bore
    major = x + r + fillet
    z = size.height - fillet if upper else fillet
    return (
        ((0, 279, 513, 537, {15000: 1854, 16000: 1858, 17000: 1870}[release]), fillet),
        ((31, 55), major), ((39, 63), y), ((47, 71, 188, 993, 1017), z),
        ((180, 985, 1009), -major), ((196, 1001, 1025), -y),
    )


def _history(raw, old, new, bore, target, former, radius, upper, release):
    driver = _fillet_driver(raw, former, release=release)
    raw, driven = bored._history(raw, old, new, bore, target, release=release)
    edited = bytearray(raw)
    previous = _values(old, bore, former, upper, release)
    revised = _values(new, target, radius, upper, release)
    for (owners, old_number), (_, value) in zip(previous, revised, strict=True):
        for offset in owners:
            bounds._patch(edited, driver+offset, (old_number,), (value,))
    return bytes(edited), driven


def update_radius_pmi(streams, former, radius):
    if b"D1@Fillet1" not in streams.get(PMI, b""):
        return {}
    pmi = bytearray(streams[PMI])
    at = caption_offset(pmi, b"D1@Fillet1", b"R<DIM>", b"Radial", dimension_type=1)
    loft.require(loft.near(unpack_from(">d", pmi, at)[0], former), "The Fillet1 PMI disagrees with D1")
    if not loft.near(former, radius):
        pack_into(">d", pmi, at, radius)
    return {PMI: bytes(pmi)}


def retarget_pmi(streams, former, radius, height, bore_radius, driven):
    updated = update_radius_pmi(streams, former, radius)
    if PMI not in streams:
        return updated
    raw = bytearray(updated.get(PMI, streams[PMI]))
    captions = [(b"D1@Plane1", b"<DIM>", b"Linear", 1, 0, height)]
    if driven:
        captions.append((b"D1@Sketch3", b"R<DIM>", b"Radial", 0, 10, bore_radius))
    for name, label, kind, dim_type, owner, value in captions:
        if name not in raw:
            continue
        at = caption_offset(raw, name, label, kind, dimension_type=dim_type, object_id=owner)
        before, = unpack_from(">d", raw, at)
        loft.require(isfinite(before) and before > 0., "Invalid native dimension in the Fillet PMI cache")
        if not loft.near(before, value):
            pack_into(">d", raw, at, value)
    return {PMI: bytes(raw)}


def rollback_bore(raw, edited, old, new, bore, target):
    # The suppressed model retains one entry circle and a reference cylinder.
    # A later journal may also carry the fully rebuilt cutter cylinder.
    kinds = []
    for pos in range(1, len(raw)-81):
        kind = raw[pos-1]
        if kind not in (43, 45):
            continue
        x, y, z, a, b, c, d, e, f, n = unpack_from(">10d", raw, pos)
        if not (loft.near(x, bore[0]) and loft.near(y, bore[1])):
            continue
        if kind == 45 and loft.near(z, old.height) and (a, b, c, d, e, f) == (0., 0., 1., 1., 0., 0.) and loft.near(n, bore[2]):
            role, elevation, radius = "rim", new.height, pos+72
        elif kind == 43 and loft.near(z, 0.) and (a, b, c, d, e, f) == (0., 0., 1., 1., 0., 0.) and loft.near(n, bore[2]):
            role, elevation, radius = "reference", 0., pos+72
        elif (kind == 45 and loft.near(z, old.height + 1e-7)
              and (a, b, c, e, f, n) == (0., 0., -1., -1., 0., 0.) and loft.near(d, bore[2])):
            role, elevation, radius = "cutter", new.height + 1e-7, pos+48
        else:
            continue
        kinds.append(role)
        for at, before, after in ((pos, x, target[0]), (pos+8, y, target[1]), (pos+16, z, elevation),
                                  (radius, bore[2], target[2])):
            if not loft.near(before, after):
                pack_into(">d", edited, at, after)
    loft.require(sorted(kinds) in (["reference", "rim"], ["cutter", "reference", "rim"]),
                 "Could not bind the unfilleted bore in the native rollback")


def _partition(streams):
    partition = streams[loft.PARTITION]
    size, = unpack_from("<I", partition, 20)
    loft.require(17000 <= size <= 64000, "Unmeasured Loft, Cut and Fillet partition")
    raw, offset = loft._unframe(partition, 0, "partition", size)
    delta_size, = unpack_from("<I", partition, offset+20)
    loft.require(5000 <= delta_size <= 16000, "Unmeasured fillet rollback frame")
    delta, end = loft._unframe(partition, offset, "deltas", delta_size)
    loft.require(end == len(partition), "Unexpected fillet partition trailer")
    return raw, delta


def qualify(payload, size, bore, radius):
    _, _, streams = loft._inputs(payload, size, size, releases=loft.LOFT_RELEASES)
    raw, _ = _partition(streams)
    graph = loft.xt.parse(raw, binary=True)
    rims = []
    for edge in graph.nodes.values():
        if edge.name != "EDGE" or graph[edge["curve"]].name != "CIRCLE":
            continue
        if {graph[index].name for index in bored.edge_surfaces(graph, edge)} == {"PLANE", "TORUS"}:
            rims.append(graph[edge["curve"]]["centre"][2])
    elevation, = rims
    upper = loft.near(elevation, size.height)
    loft.require(upper or loft.near(elevation, 0.), "The fillet is outside the original bore caps")
    replacements(streams, size, size, bore, bore, radius, radius, upper=upper, release=loft.format_from_streams(streams))
    return upper


def replacements(streams, old, new, bore, target, former, radius, *, upper=True, update_labels=True, release=17000):
    check_fit(old, bore, former, upper=upper)
    check_fit(new, target, radius, upper=upper)
    raw, delta = _partition(streams)
    history, driven = _history(streams[loft.HISTORY], old, new, bore, target, former, radius, upper, release)
    result = {
        loft.HISTORY: history,
        loft.GHOST: loft._write_partition(streams[loft.GHOST], old, new, ghost=True),
        loft.PARTITION: loft._frame(loft._replace_graph(raw, old, new, bore=(bore, target),
                                                        fillet=(former, radius, upper)))
                        + bored._rollback(delta, old, new, bore=(bore, target), upper=upper),
    }
    if not loft.near(old.lower, new.lower) or not loft.near(old.height, new.height):
        result.update(bounds.stream_bounds(streams, old, new, configuration_widths=(22076, 22264), release=release))
    if update_labels:
        labels = bounds.dimension_labels(streams[bounds.KEYWORDS], old, new)
        if driven and not loft.near(bore[2], target[2]):
            labels = bounds._dimension_label(labels, bore[2], target[2], bored.BORE_LABEL)
        if not loft.near(former, radius):
            labels = bounds._dimension_label(labels, former, radius, FILLET_LABEL)
        result[bounds.KEYWORDS] = labels
    result.update(update_radius_pmi(streams, former, radius))
    return result


def rewrite(payload, old, new, bore, target, former, radius, *, upper=True):
    codec, archive, streams = loft._inputs(payload, old, new, releases=loft.LOFT_RELEASES)
    changes = replacements(streams, old, new, bore, target, former, radius, upper=upper,
                           release=loft.format_from_streams(streams))
    if (loft.same_size(old, new) and loft.near(former, radius)
            and all(loft.near(a, b) for a, b in zip(bore, target, strict=True))):
        return payload
    data = codec["rewrite_archive"](archive, changes, relocate=True)
    return omit_display(codec, codec["parse_archive"](data))
