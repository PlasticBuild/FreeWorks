# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the depth of its first Pad.

native_pad_stretch writes the file; this module decides when it may, and checks the stretched solid against the
solid FreeCAD rebuilt from the edited tree, so the saved part is the one on screen."""
import os
import tempfile

from . import native_pad_stretch as stretch


class NotThisEdit(stretch.Refused):
    """The change is something other than the first Pad's depth."""


def source_bytes(body, source):
    """The source part's bytes, refused when they are not the bytes the part was opened from (FwSourceSha, stored at
    open by part.mark_source_body; a document from before 0.5.0 has none and is read as it is now)."""
    from hashlib import sha256
    with open(source, "rb") as stream:
        data = stream.read()
    opened = getattr(body, "FwSourceSha", "")
    if opened and sha256(data).hexdigest() != opened:
        raise stretch.Refused("The SOLIDWORKS file changed on disk after it was opened here; open it again, then "
                              "make the change")
    return data


def publish(result, path):
    """Write result to path: a temporary file in the same folder (.tmp, so a crash leaves nothing that SOLIDWORKS
    lists as a part), the first backup of what was there, then one rename."""
    folder = os.path.dirname(os.path.abspath(path))
    handle, temporary = tempfile.mkstemp(prefix=".fw-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(result)
        from . import save as savemod
        savemod._backup(path)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise


def _rows(fingerprint):
    """The per-object rows of a save_guard fingerprint (the shape key before '#' is left out)."""
    return fingerprint.partition("#")[2].split("|")


def _values(row):
    head, _, rest = row.partition("[")
    return head, rest[:-1].split(";") if rest.endswith("]") else [rest]


def _moved_sketch(old_row, new_row, group):
    """True when only the placement of an attached sketch changed: it follows the face it is attached to (since
    reader050-f a sketch on a Pad's end face moves with the Pad Length)."""
    old_head, old_values = _values(old_row)
    new_head, new_values = _values(new_row)
    if old_head != new_head or "/Sketcher::SketchObject/" not in old_head or len(old_values) != len(new_values):
        return False
    differ = [(a, b) for a, b in zip(old_values, new_values) if a != b]
    if len(differ) != 1 or not differ[0][0].startswith("P") or not differ[0][1].startswith("P"):
        return False
    name = old_head.split("/")[0]
    sketch = next((o for o in group if getattr(o, "Name", None) == name), None)
    return str(getattr(sketch, "MapMode", "Deactivated")) != "Deactivated"


def changed_rows(stored, now, group):
    """The fingerprint rows that differ, leaving out attached sketches that only moved with their face."""
    before, after = _rows(stored), _rows(now)
    if len(before) != len(after):
        return None
    return [(a, b) for a, b in zip(before, after) if a != b and not _moved_sketch(a, b, group)]


def first_pad_edit(body):
    """(Pad, new depth in metres) when the first Pad's Length is the only change since the part was opened."""
    from . import save_guard
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    pads = [o for o in body.Group if getattr(o, "TypeId", "") == "PartDesign::Pad"]
    if not pads:
        raise NotThisEdit("The part has no Pad")
    pad = pads[0]
    changed = changed_rows(stored, save_guard.fingerprint(body), body.Group)
    if changed is None:
        raise NotThisEdit("Features were added or deleted")
    if len(changed) != 1:
        raise NotThisEdit("%d features changed" % len(changed))
    (old_row, new_row), = changed
    old_head, old_values = _values(old_row)
    new_head, new_values = _values(new_row)
    if old_head != new_head or not new_head.startswith("%s/PartDesign::Pad/" % pad.Name):
        raise NotThisEdit("The change is not in the first Pad")
    if len(old_values) != len(new_values):
        raise NotThisEdit("The first Pad changed more than its depth")
    differ = [(a, b) for a, b in zip(old_values, new_values) if a != b]
    if len(differ) != 1 or not differ[0][1].startswith("Length="):
        raise NotThisEdit("The first Pad changed more than its depth")
    if pad.Type not in ("Length", 0) or getattr(pad, "Midplane", False):
        raise NotThisEdit("The first Pad is not a one-direction blind Pad")
    return pad, getattr(pad.Length, "Value", pad.Length) / 1000.


def _close(a, b, tol):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def features_mm(solid):
    """The stretched solid's corners and circles (mm; circles with their unit normal) for native_shape_match."""
    circles = [tuple(c * 1000. for c in solid.get(n, "centre")) + (solid.get(n, "radius") * 1000.,
                                                                    tuple(solid.get(n, "normal")))
               for n in solid.nodes.values() if solid.k(n) == 31]
    return stretch.vertices_mm(solid), circles


def problems(shape, solid):
    from .native_shape_match import explain
    return explain(shape, *features_mm(solid))


def matches(shape, solid):
    """True when FreeCAD's rebuilt solid agrees with the stretched one (see native_shape_match)."""
    return not problems(shape, solid)


def source_solid(data):
    """The saved solid of the part as opened (for the refusal text)."""
    from .native_body_position import codecs as load
    from .sw2fc import xt
    archive_codec, graph_codec = load()
    streams = archive_codec["parse_archive"](data).streams
    return stretch.Solid(graph_codec["decode"](xt, stretch.split_partition(streams[stretch.PARTITION].expanded)[0]))


def refusal(text, shape, tried, solids, source):
    """'No stretch matches' with the closest candidate's differences, and the likely cause when FreeCAD left a
    later feature where it was. source() gives the part's solid as opened."""
    from .native_shape_match import left_behind, summary
    text = summary(text, tried)
    if tried:
        best = min(range(len(tried)), key=lambda i: len(tried[i]))
        try:
            why = left_behind(shape, features_mm(solids[best]), features_mm(source()))
        except Exception:       # the text is a help only
            why = ""
        if why:
            text = "%s; %s" % (text, why)
    return text


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises stretch.Refused with the technical reason."""
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    pad, depth = first_pad_edit(body)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise stretch.Refused("FreeCAD's rebuilt Body is not one solid")
    data = source_bytes(body, source)
    tried, solids = [], []

    def accept(solid):
        found = problems(shape, solid)
        tried.append(found)
        solids.append(solid)
        return not found
    try:
        result, details = stretch.rewrite(data, depth, accept=accept)
    except stretch.Refused as exc:
        if "No stretch matches" not in str(exc):
            raise
        raise stretch.Refused(refusal(str(exc), shape, tried, solids, lambda: source_solid(data))) from None
    publish(result, path)
    return details
