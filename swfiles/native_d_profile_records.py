# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep the original D sketch, Pad length, display dimensions and bounds in agreement."""

from math import dist, hypot, isclose
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring, tostring

from .native_d_profile_partition import ordinates
from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _length_format
from .native_corner_mirror_labels import _declaration, _string
from .native_formed_recipient_metadata import (
    DISPLAY_STAMP,
    HEADER_BOX_FROM_END,
    HEADER_BOX_PREFIX,
    HEADER_BOX_SUFFIX,
    HEADER_CLASS,
    PLANE,
    VIEW_CLASS,
)
from .native_obround_pmi_identity import _CONFIG
from .native_obround_pad_history import rewrite_d_profile_depth
from .native_patterned_cut_depth_bounds import patch_box
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.named_rectangles import handles
from .sldtree.raw_array_sketches import _record_heads, _tables


def _wide_class(s):
    return pack("<3H", 65535, 1, len(s)) + s.encode("ascii")


def _model_fields(r, c):
    shape = ordinates(r, c)
    arc = shape[(31, 44)]["centre"]
    lower, upper = shape[(29, 45)]["pvec"], shape[(29, 46)]["pvec"]
    radius_projection = hypot(*arc[:2]) if arc[0] or arc[1] else r
    return arc, lower, upper, radius_projection


def _edit_history(data, old, new, old_depth):
    ns = read_names(data)
    rows = [v for v in read_scalars(data, ns, sw_version=17000) if not v.retired]
    owners = [r for r in ns if r.object_id is not None]
    require(
        [o.object_id for o in owners[-2:]] == [26, 34]
        and [r.object_id for r in rows] == [27, 28, 29]
        and rows[2].value == old_depth
        and all(isclose(v.value, w, abs_tol=2e-14, rel_tol=0) for v, w in zip(rows[:2], old)),
        "Expected two D-profile dimensions and the original Pad length",
    )
    sk, pad = owners[-2:]
    rad, chord, _ = rows
    h = data[sk.offset : pad.offset]
    groups = _tables(h, _record_heads(h))
    ix = next((i for i, g in enumerate(groups) if g[2]), -1)
    require(
        ix >= 0 and len(groups) - ix == 3 and [len(g[1]) for g in groups[ix:]] == [3, 1, 1],
        "Changed D sketch topology",
    )
    points, line, arc = [t[1] for t in groups[ix:]]
    require(
        unpack_from("<HH", h, arc[0] + 64) == unpack_from("<HH", h, line[0] + 64) == (0, 1)
        and unpack_from("<H", h, arc[0] + 84)[0] == 2
        and (
            h[rad.offset - sk.offset + 29 : rad.offset - sk.offset + 55]
            == pack("<BBIiiHHii", 0, 0, 3, 2, 0, 0x80BC, 0, -1, 0)
        )
        and handles(data, chord.offset + 43, 0x80AF) in ((0, 1), (1, 0), [0, 1], [1, 0])
        and data[chord.offset + 29 : chord.offset + 43] == pack("<BBIii", 0, 0, 1, 2, 0),
        "The radial and chord constraints do not drive the intended arc and endpoints",
    )
    require(
        h.count(_wide_class("moDisplayRadialDim_c")) == h.count(_wide_class("moDisplayDistanceDim_c")) == 1,
        "Ambiguous D-profile display owners",
    )
    ri = h.index(_wide_class("moDisplayRadialDim_c")) + 786
    linear = h.index(_wide_class("moDisplayDistanceDim_c"))
    require(
        h[ri + 8 : ri + 16] == pack("<d", -1.0)
        and h[ri + 242 : ri + 258] == pack("<4I", 8, 16, 1, 1)
        and h[linear + 1027 : linear + 1043] == pack("<4I", 8, 16, 1, 1),
        "Unrecognized sketch dimension display layout",
    )

    def fields(pair):
        radius, length = pair
        center, lower, upper, projection = _model_fields(radius, length)
        return [
            (points[0] + 66, lower[:2]),
            (points[1] + 66, upper[:2]),
            (points[2] + 66, center[:2]),
            (rad.offset - sk.offset, [radius]),
            (chord.offset - sk.offset, [length]),
            (ri, [radius]),
            (ri + 16, center),
            (ri + 64, center),
            (ri + 234, [projection]),
            (ri + 258, [radius]),
            (linear - 52, upper),
            (linear + 849, upper),
            (linear + 873, upper),
            (linear + 1019, [length]),
            (linear + 1043, [length]),
        ]

    edited = bytearray(h)
    for (at, b), (_, a) in zip(fields(old), fields(new)):
        patch_box(edited, at, b, a)
    labels = [next(n.value for n in ns if n.offset == r.name_offset) for r in rows]
    return data[: sk.offset] + bytes(edited) + data[pad.offset :], (sk.value, pad.value, *labels)


def _boxes(r, c, height):
    center, lo, hi, _ = _model_fields(r, c)
    extent = r + center[0]
    mid = (extent / 2, center[1], height / 2)
    half = (extent / 2, c / 2, height / 2)

    def box(axes, padding):
        ctr = tuple(mid[i] if i in axes else 0.0 for i in range(3))
        span = tuple(half[i] * padding if i in axes else 0.0 for i in range(3))
        high = tuple(a + b for a, b in zip(ctr, span))
        low = tuple(a - b for a, b in zip(ctr, span))
        return (*ctr, *high, *low, dist(high, ctr))

    x, y, z = [v * 1.1 for v in half]
    return [
        box((0, 1, 2), 1.0),
        box((0, 1), 1.1),
        box((0, 2), 1.1),
        box((1, 2), 1.1),
        (x, -x, y, -y),
        (x, -x, z, -z),
        (z, -z, y, -y),
    ]


def _bounds(streams, old, new):
    source, header, light = (streams[k] for k in (CONFIG, HEADER, LIGHTWEIGHT))
    at = source.index(PLANE) + 52
    head = len(header) - HEADER_BOX_FROM_END
    require(
        source.count(PLANE) == 1
        and header == streams["Header2"]
        and header.startswith(HEADER_CLASS)
        and header[head - len(HEADER_BOX_PREFIX) : head] == HEADER_BOX_PREFIX
        and header[head + 80 :].startswith(HEADER_BOX_SUFFIX)
        and source[at - 8 : at] == bytes(7) + b"\x01"
        and source[at : at + 80] == header[head : head + 80] == light[4:84]
        and len(light) == 1437
        and light.startswith(VIEW_CLASS, 92)
        and streams[DISPLAY_STAMP][:4] == light[:4] == streams["ModelStamps"][4:8],
        "Changed D-profile cached bound owners",
    )
    a, b, c = map(bytearray, (source, header, light))
    p, q = _boxes(*old), _boxes(*new)
    for buf, off in ((a, at), (b, head), (c, 4)):
        patch_box(buf, off, p[0], q[0])
    for i, off in enumerate((341, 735, 1133, 545, 939, 1337), 1):
        patch_box(c, off, p[i], q[i])
    return {CONFIG: bytes(a), HEADER: bytes(b), "Header2": bytes(b), LIGHTWEIGHT: bytes(c)}


def edit_records(streams, old_radius_m, old_chord_m, radius_m, chord_m, *, old_depth=0.008, depth=0.008):
    """Return changed model streams only, preserving existing names, PMI keys and user metadata."""
    old = (old_radius_m, old_chord_m)
    new = (radius_m, chord_m)
    h, names = _edit_history(streams[HISTORY], old, new, old_depth)
    result = _bounds(streams, (*old, old_depth), (*new, depth))
    sk, pad, rad, chord, pad_driver = names
    require(pad_driver == "D1", "Unexpected Pad depth label")
    if depth != old_depth:
        h = rewrite_d_profile_depth(h, sk, pad, old_depth, depth)
    cfg = streams[CONFIG]
    start = _declaration(cfg, b"moNodeName_c")
    stem, _ = _string(cfg, start)
    pmi = bytearray(streams[PMI])
    doc = streams[KEYWORDS]
    pos = doc.index(b"<?xml ")
    root = fromstring(doc[pos:])
    require(
        root.get("Name") == stem and _length_format(cfg, read_classes(cfg)) == (0.0254, 2),
        "Unexpected D-profile units or title",
    )
    (skel,) = root.findall('Sketch[@id="26"]')
    require(skel.get("Name") == sk, "Mismatched named sketch")
    pad_owner = b"<objID=0>"
    pad_value = caption_offset(
        pmi, (pad_driver + "@" + pad).encode(), b"<DIM>", b"Linear", dimension_type=1, object_id=0,
        reference_owner=pad_owner, qualified_owner=pad_owner + _CONFIG + (stem + ".SLDPRT>").encode(),
    )
    require(unpack_from(">d", pmi, pad_value)[0] == old_depth, "The Pad annotation differs from its native length")
    if depth != old_depth:
        extrusion, = root.findall('Extrusion[@id="34"]')
        dim, = extrusion.findall("Dimension")
        require(extrusion.get("Name") == pad and dim.get("Name") == pad_driver
                and dim.text == format(old_depth / 0.0254, ".2f").rstrip("0").rstrip("."),
                "The indexed Pad length differs from its native dimension")
        dim.text = format(depth / 0.0254, ".2f").rstrip("0").rstrip(".")
        pack_into(">d", pmi, pad_value, depth)
    for label, display, subtype, role, prefix, was, want in (
        (rad, b"R<DIM>", b"Radial", 10, "R", old[0], new[0]),
        (chord, b"<DIM>", b"Linear", 11, "", old[1], new[1]),
    ):
        bare = f"<objID={role}>".encode()
        component = bare + _CONFIG + (stem + ".SLDPRT>").encode()
        at = caption_offset(
            pmi,
            (label + "@" + sk).encode(),
            display,
            subtype,
            object_id=role,
            reference_owner=bare,
            qualified_owner=component,
        )
        require(
            abs(unpack_from(">d", pmi, at)[0] - was) < 2e-14,
            "The D-profile semantic value belongs to another size",
        )
        (dim,) = [d for d in skel.findall("Dimension") if d.get("Name") == label]
        def caption(value):
            return prefix + format(value / 0.0254, ".2f").rstrip("0").rstrip(".")

        require(dim.text == caption(was), "The dimension index differs from its sketch")
        if was != want:
            pack_into(">d", pmi, at, want)
            dim.text = caption(want)
    if old == new and old_depth == depth:
        return {}
    result[HISTORY] = h
    result[PMI] = bytes(pmi)
    result[KEYWORDS] = doc[: doc.index(b"?>", pos) + 2] + b"\r\n" + tostring(root, encoding="utf-8") + b"\r\n"
    return {k: v for k, v in result.items() if v != streams[k]}
