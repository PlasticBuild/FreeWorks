# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bounding boxes and owned Pad annotations for the measured 2024 obround."""
from math import isfinite, sqrt
from struct import pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import quoteattr

from .native_body_position import CONFIG, KEYWORDS, LIGHTWEIGHT, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _length_format
from .native_formed_recipient_metadata import (
    DISPLAY_STAMP, HEADER_BOX_FROM_END, HEADER_BOX_PREFIX, HEADER_BOX_SUFFIX,
    HEADER_CLASS, PLANE, VIEW_CLASS,
)
from .native_grid_labels import MODEL_HEADER
from .native_patterned_cut_depth_bounds import patch_box
from .sldtree.archive import read_classes


def _boxes(depth):
    half = depth / 2
    # The stored radius runs from the midpoint to the positive bounding corner.
    # Compute it in that order to reproduce the native rounding on restoration.
    half_x = .025 - .01
    tight = (.01, 0., half, .025, .005, depth, -.005, -.005, 0.,
             sqrt(half_x ** 2 + .005 ** 2 + half ** 2))
    span = half + half * .1
    top, bottom = half + span, half - span
    center = (top + bottom) / 2
    half_z = top - center
    half_x, half_y = .0165, .0055
    xy = (.01, 0., 0., .0265, half_y, 0., -.0065, -half_y, 0., sqrt(half_x ** 2 + half_y ** 2))
    xz = (.01, 0., center, .0265, 0., top, -.0065, 0., bottom, sqrt(half_x ** 2 + half_z ** 2))
    yz = (0., 0., center, 0., half_y, top, 0., -half_y, bottom, sqrt(half_y ** 2 + half_z ** 2))
    return tight, xy, xz, yz, (span, -span)


def _bounds(streams, before, after):
    config, header, light = (streams[k] for k in (CONFIG, MODEL_HEADER, LIGHTWEIGHT))
    require(config.count(PLANE) == 1, "Expected one obround configuration bounds owner")
    config_box = config.index(PLANE) + 52
    header_box = len(header) - HEADER_BOX_FROM_END
    require(header == streams["Header2"] and header.startswith(HEADER_CLASS)
            and header_box >= len(HEADER_BOX_PREFIX)
            and header[header_box-len(HEADER_BOX_PREFIX):header_box] == HEADER_BOX_PREFIX
            and header[header_box+80:].startswith(HEADER_BOX_SUFFIX),
            "The two native obround model headers or their bounds differ")
    revisions = streams["ModelStamps"]
    stamp = streams[DISPLAY_STAMP]
    require(len(light) == 1437 and light.startswith(VIEW_CLASS, 92)
            and len(stamp) == 6 and len(revisions) == 12 and stamp[:4] == light[:4] == revisions[4:8],
            "The obround viewport and model revisions disagree")
    require(config[config_box-8:config_box] == bytes(7) + b"\x01"
            and config[config_box:config_box+80] == header[header_box:header_box+80] == light[4:84],
            "The obround configuration, model header and lightweight bounds disagree")
    old, new = _boxes(before), _boxes(after)
    config, header, light = map(bytearray, (config, header, light))
    for data, offset in ((config, config_box), (header, header_box), (light, 4)):
        patch_box(data, offset, old[0], new[0])
    for i, offset in enumerate((341, 735, 1133), 1):
        patch_box(light, offset, old[i], new[i])
    for offset in (955, 1337):
        patch_box(light, offset, old[-1], new[-1])
    header = bytes(header)
    return {CONFIG: bytes(config), MODEL_HEADER: header, "Header2": header, LIGHTWEIGHT: bytes(light)}


def _index(xml, config, pad, before, after):
    start = xml.find(b"<?xml ")
    require(start in (0, 1), "Unexpected obround keyword framing")
    root = fromstring(xml[start:])
    rows = [x for x in root if x.get("Name") == pad]
    require(root.tag == "Keywords" and len(rows) == 1 and rows[0].tag == "Extrusion"
            and rows[0].get("id") == "35" and rows[0].get("Type") == "Boss-Extrude"
            and len(rows[0]) == 1 and rows[0][0].tag == "Dimension"
            and rows[0][0].attrib == {"Name": "D1"}, "The indexed dimension is outside the native obround Pad")
    unit, places = _length_format(config, read_classes(config))
    require((unit, places) == (.0254, 2), "Unknown obround display unit or precision")
    def label(value):
        return format(value / unit, ".2f").rstrip("0").rstrip(".")
    old, new = label(before), label(after)
    require(rows[0][0].text == old, "The obround Pad index disagrees with its native depth")
    prefix = ('<Extrusion id="35" Name=' + quoteattr(pad)
              + ' Type="Boss-Extrude"><Dimension Name="D1">').encode()
    token = prefix + old.encode() + b"</Dimension></Extrusion>"
    require(xml.count(token) == 1, "Unknown native obround Pad keyword record")
    p = xml.index(token) + len(prefix)
    return xml[:p] + new.encode() + xml[p+len(old):]


def rewrite_annotations(streams, pad_name, before_m, after_m, *, local_pmi=False):
    """Return changed expanded members. Inputs use the native metre unit."""
    require(all(isfinite(v) and v > 0 for v in (before_m, after_m)), "The obround Pad depth must be positive")
    changed = _bounds(streams, before_m, after_m)
    pmi = bytearray(streams[PMI])
    at = caption_offset(pmi, ("D1@" + pad_name).encode(), b"<DIM>", dimension_type=1,
                        reference_owner=b"<objID=0>" if local_pmi else None)
    require(unpack_from(">d", pmi, at)[0] == before_m, "The semantic obround Pad depth disagrees")
    pack_into(">d", pmi, at, after_m)
    changed[PMI] = bytes(pmi)
    changed[KEYWORDS] = _index(streams[KEYWORDS], streams[CONFIG], pad_name, before_m, after_m)
    return {name: data for name, data in changed.items() if data != streams[name]}

