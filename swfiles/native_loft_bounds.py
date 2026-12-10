# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bounds and offset witnesses in the measured circular Loft archives."""

from math import hypot, isfinite
import re
from struct import pack_into, unpack_from

from .native_partial_revolve_bounds import near, require


CONFIG = "Contents/Config-0"
HEADER = CONFIG + "-ModelHeader"
LIGHT = CONFIG + "-LWDATA"
KEYWORDS = "swXmlContents/KeyWords"
DATUM_LABEL = re.compile(rb'(<Feature id="[0-9]+" Name="Plane1" Type="Plane"><Dimension Name="D1">)'
                        rb'([0-9]+(?:\.[0-9]+)?)(</Dimension></Feature>)')
BOX_SLACK = 1e-7


def _patch(payload, offset, original, replacement):
    stored = unpack_from(f"<{len(original)}d", payload, offset)
    require(all(near(a, b) for a, b in zip(stored, original, strict=True)),
            f"The native Loft bounds at {offset} do not match the original sketch dimensions")
    for index, (old, new) in enumerate(zip(original, replacement, strict=True)):
        if old != new:
            pack_into("<d", payload, offset + index * 8, new)


def _extent(size):
    center = size.height / 2
    radial = size.lower + BOX_SLACK
    padded = radial * 1.1
    half_z = (center + BOX_SLACK) * 1.1
    return center, radial, padded, center - half_z, center + half_z


def _tight(size):
    center, radial, _, _, _ = _extent(size)
    return (0., 0., center, radial, radial, size.height + BOX_SLACK, -radial, -radial, -BOX_SLACK,
            hypot(radial, radial, center + BOX_SLACK))


def _projected(size):
    center, _, padded, bottom, top = _extent(size)
    return (
        (0., 0., 0., padded, padded, 0., -padded, -padded, 0., hypot(padded, padded)),
        (0., 0., center, padded, 0., top, -padded, 0., bottom, hypot(padded, top-center)),
        (0., 0., center, 0., padded, top, 0., -padded, bottom, hypot(padded, top-center)),
        (0., 0., size.height, padded, padded, size.height, -padded, -padded, size.height, hypot(padded, padded)),
    )


def history_bounds(edited, owners, drive, old, new, loft, *, release=17000):
    old_center, _, old_rad, old_bottom, old_top = _extent(old)
    new_center, _, new_rad, new_bottom, new_top = _extent(new)

    def words(owner, offsets, before, after):
        for offset in offsets:
            _patch(edited, owner + offset, (before,), (after,))

    front, top, right, datum = (owners[name].offset for name in ("Front Plane", "Top Plane", "Right Plane", "Plane1"))
    for start, positive, negative in (
        (front, (295, 434, 450), (287, 442, 458)),
        (top, (477,), (283, 485)),
        (right, (295, 497), (505,)),
        (datum, (285, 421, 437), (277, 429, 445)),
    ):
        words(start, positive, old_rad, new_rad)
        words(start, negative, -old_rad, -new_rad)

    edge_offset = {15000: 637, 16000: 641, 17000: 645}[release]
    display_edge, = unpack_from("<d", edited, datum + edge_offset)
    require(isfinite(display_edge) and display_edge > 0, "Invalid Loft datum display bounds")
    # A native dimension edit can retain an earlier interactive plane size.
    new_edge = new_rad if near(display_edge, old_rad) else display_edge
    words(datum, (edge_offset, edge_offset + 16), display_edge, new_edge)
    words(datum, (edge_offset + 8, edge_offset + 24), -display_edge, -new_edge)

    words(top, (299,), old_bottom, new_bottom)
    words(right, (303,), old_top, new_top)
    for owner, a, b in ((top, 493, 501), (right, 481, 489)):
        words(owner, (a,), old_top-old_center, new_top-new_center)
        words(owner, (b,), old_bottom-old_center, new_bottom-new_center)
    words(top, (540,), old_center, new_center)
    words(right, (544,), old_center, new_center)
    words(datum, (293, 355), old.height, new.height)
    words(drive, (0, 47, 236, 397, 421, 559, 583), old.height, new.height)
    words(datum, (404,), -old.height, -new.height)
    if near(unpack_from('<d', edited, drive + 317)[0], old.height/10):
        words(drive, (317,), old.height/10, new.height/10)
    words(loft, (-47,), -old.height, -new.height)


def _dimension_label(xml, old, new, pattern=DATUM_LABEL, *, optional=False):
    matches = tuple(pattern.finditer(xml))
    if optional and not matches:
        return xml
    require(len(matches) == 1, "Cannot locate the original Loft offset display dimension")
    item, = matches
    text = item[2].decode("ascii")
    precision = len(text.partition(".")[2])
    formats = tuple(factor for factor in (1000., 1/.0254)
                    if abs(float(text)-old*factor) <= .5001 * 10**-precision)
    require(len(formats) == 1, "Unrecognized Loft offset display units")
    value = f"{new*formats[0]:.{max(precision, 2)}f}".encode("ascii")
    return xml[:item.start(2)] + value + xml[item.end(2):]


def dimension_labels(xml, old, new):
    if not near(old.height, new.height):
        xml = _dimension_label(xml, old.height, new.height)
    for sketch, before, after in ((b"Sketch1", old.lower, new.lower), (b"Sketch2", old.upper, new.upper)):
        if near(before, after):
            continue
        label = re.compile(rb'(<Sketch id="[0-9]+" Name="' + sketch
                           + rb'" Dissectable="true"><Dimension Name="D1">R)([0-9]+(?:\.[0-9]+)?)(</Dimension></Sketch>)')
        xml = _dimension_label(xml, before, after, label, optional=True)
    return xml


def stream_bounds(streams, old, new, *, configuration_widths=(21988, 22020, 22052, 22176, 22208, 22240),
                  release=17000):
    original = streams[LIGHT]
    config, header, light = map(bytearray, (streams[CONFIG], streams[HEADER], original))
    secondary = unpack_from("<I", config, 14)[0] + 18
    # The preceding name and material strings can have different lengths.
    config_box = secondary - 464
    contraction, header_box = {15000: (484, 124), 16000: (334, 156), 17000: (0, 160)}[release]
    require(config_box >= 18 and len(config) - secondary + contraction in configuration_widths
            and unpack_from("<I", config, secondary)[0] == len(config) - secondary - 4
            and len(original) == 1819 and header == streams["Header2"],
            "The Loft definition, lightweight bounds and model header do not agree")
    box = original[4:84]
    require(config[config_box:config_box + 80] == box and header[-header_box:-header_box + 80] == box,
            "The three original Loft bounding boxes do not agree")
    for data, at in ((config, config_box), (header, len(header) - header_box), (light, 4)):
        _patch(data, at, _tight(old), _tight(new))
    for position, before, after in zip((341, 735, 1133, 1521), _projected(old), _projected(new), strict=True):
        _patch(light, position, before, after)
    _patch(light, 1489, (old.height,), (new.height,))
    _patch(light, 1697, (-old.height,), (-new.height,))
    old_extent = _extent(old)[2]
    new_extent = _extent(new)[2]
    _patch(light, 1725, (old_extent, -old_extent, old_extent, -old_extent),
           (new_extent, -new_extent, new_extent, -new_extent))
    return {CONFIG: bytes(config), HEADER: bytes(header), "Header2": bytes(header), LIGHT: bytes(light)}

