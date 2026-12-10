# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move a dimension label in a drawing's Contents/Definition (Save As of a dragged dimension)."""

import struct

from .dims import DimensionError, read_dimensions


def move_dimension_text(definition, name, xy, keywords_xml=None, view=None):
    """Return a copy of definition with dimension ``name``'s label point at xy (sheet metres).

    Only the label x, y in the dimension object change (z and everything else are kept). When several
    dimensions share a name (D1 in two views), name it "D1@Drawing View2" or pass ``view`` (both need
    keywords_xml). The result is re-read to prove it.
    """
    if "@" in name and view is None:
        name, view = name.split("@", 1)
    if view is not None and not keywords_xml:
        raise DimensionError("Choosing a dimension by view needs the drawing's KeyWords XML")
    found = read_dimensions(definition, keywords_xml)
    hits = [d for d in found if d["name"] == name and (view is None or d["view"] == view)]
    if not hits:
        raise DimensionError("No dimension %r%s" % (name, " in %s" % view if view else ""))
    if len(hits) > 1:
        raise DimensionError("Dimension %r is in several views; say which" % name)
    at = hits[0]["label_offset"]
    out = bytearray(definition)
    struct.pack_into("<2d", out, at, float(xy[0]), float(xy[1]))
    out = bytes(out)
    again = [d for d in read_dimensions(out, keywords_xml) if d["label_offset"] == at]
    if not again or abs(again[0]["text_xy"][0] - xy[0]) > 1e-12 or abs(again[0]["text_xy"][1] - xy[1]) > 1e-12:
        raise DimensionError("Label move did not read back")
    return out
