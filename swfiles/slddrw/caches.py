# SPDX-License-Identifier: LGPL-2.1-or-later
"""Display caches of native drawings (.slddrw) when views are added without SOLIDWORKS.

Contents/VBLists is an MFC archive: u32 view count, then one uiViewBucket_c object per drawing view
(edge polylines of the view in MODEL coordinates, the component instance name "<part>-N@<view>"),
then once per referenced model: its path, lights, visual properties, body tessellation, body info
and reference planes. Every bucket is one archive object, so the class indices of everything after
the buckets depend on the view count.

SOLIDWORKS writes drawings without VBLists (and without Preview) and rebuilds it on open when the
model can be loaded (witness: Multi-Sheet-Control saved without it, re-saved by SOLIDWORKS 2024 with
one bucket per view). PC test drwcache-01 (SOLIDWORKS 2024, read-only): drawings with VBLists and/or
DisplayLists removed, or swapped for a 1-view drawing's (missing the added view), all opened with 0 errors
and 0 warnings, needed no rebuild, and reported the same views, edges, dimensions and notes as the control.
The model must be loadable (it is: FreeWorks saves beside the part); without it the views would be empty. So for a drawing with added views the writer drops the stale cache instead of
writing a partial one; drop_streams() removes streams from the container and keeps every other
packed byte as it is.
"""

import struct

from ..sldasm import container

VBLISTS = "Contents/VBLists"
PREVIEWS = ("Preview", "PreviewPNG")
VIEW_CACHES = (VBLISTS,)


def drop_streams(raw, names):
    """Bytes of the container ``raw`` without the named streams (missing names are ignored)."""
    arch = container.parse(raw)
    names = [n for n in names if n in arch.streams]
    if not names:
        return raw
    keep = sorted((s for s in arch.streams.values() if s.name not in names), key=lambda s: s.local)
    gone = [arch.streams[n] for n in names]
    out, cursor, moved = bytearray(), 0, {}
    for s in sorted(arch.streams.values(), key=lambda e: e.local):
        if s in gone:
            out += raw[cursor:s.local]
            cursor = s.end
            continue
        out += raw[cursor:s.local]
        moved[s.name] = len(out)
        out += raw[s.local:s.end]
        cursor = s.end
    out += raw[cursor:arch.central]
    new_central = len(out)
    order = sorted(arch.streams.values(), key=lambda e: e.central)
    for i, s in enumerate(order):
        end = order[i + 1].central if i + 1 < len(order) else arch.footer
        if s in gone:
            continue
        entry = bytearray(raw[s.central:end])
        struct.pack_into("<I", entry, 42, moved[s.name] - container.OFFSET_BIAS)
        out += entry
    size = len(out) - new_central
    footer = bytearray(raw[arch.footer:])
    count = len(keep)
    struct.pack_into("<HHII", footer, 8, count, count, size, new_central - container.OFFSET_BIAS)
    out += footer
    result = bytes(out)
    check = container.parse(result)
    if set(check.streams) != set(arch.streams) - set(names):
        raise container.ContainerError("stream list wrong after dropping %s" % names)
    for n, s in check.streams.items():
        if s.data != arch.streams[n].data:
            raise container.ContainerError("stream %r changed while dropping" % n)
    return result


def view_buckets(vblists):
    """(count, [(start, end, instance_name)]) of the view buckets in a VBLists body."""
    count = struct.unpack_from("<I", vblists)[0]
    if vblists[4:10] != b"\xff\xff\x01\x00\x0e\x00" or vblists[10:24] != b"uiViewBucket_c":
        raise ValueError("VBLists does not start with uiViewBucket_c")
    starts = [24]
    tail = vblists.find(b"\xff\xff\x01\x00\x10\x00moAmbientLight_c")
    pos = 24
    names = []
    while len(names) < count:
        cs = vblists.find(b"\xff\xfe\xff", pos, tail)
        if cs < 0:
            raise ValueError("bucket name missing")
        n = vblists[cs + 3]
        names.append(vblists[cs + 4:cs + 4 + 2 * n].decode("utf-16le"))
        nxt = vblists.find(b"\x01\x80", cs, tail) if len(names) < count else -1
        if len(names) < count:
            if nxt < 0:
                raise ValueError("next bucket missing")
            starts.append(nxt + 2)
        pos = cs + 4 + 2 * n
    return count, [(starts[i], starts[i + 1] - 2 if i + 1 < count else None, names[i]) for i in range(count)], tail


# ---------------------------------------------------------------- swXmlContents/KeyWords
KEYWORDS = "swXmlContents/KeyWords"


def _xml_attr(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def _sorted_insert(body, tag, new_el, new_id):
    """Insert new_el among the top-level <tag .../> elements, kept sorted by id as text (SOLIDWORKS order)."""
    import re
    best = None
    for m in re.finditer(r'<%s id="([^"]*)"[^>]*?(?:/>|>.*?</%s>)' % (tag, tag), body):
        if _depth(body, m.start()) != 1:
            continue
        if m.group(1) > new_id and best is None:
            best = m.start()
        last = m.end()
    if best is None:
        best = last
    return body[:best] + new_el + body[best:]


def _depth(body, pos):
    import re
    depth = 0
    for m in re.finditer(r"<(/?)([A-Za-z]+)[^>]*?(/?)>", body[:pos]):
        if m.group(2) == "xml":
            continue
        if m.group(1):
            depth -= 1
        elif not m.group(3):
            depth += 1
    return depth


def keywords_add_view(raw, sheet, view, model_file, configuration, instance, part_title, ids):
    """KeyWords bytes with one added drawing view.

    ``ids``: Definition feature ids of the new view's objects, from the Definition insert:
    {"reference": n, "detail_folder": (n, name), "planes": [(n, name), (n, name)], "sketches": [(n, name), ...]}.
    SOLIDWORKS adds, per model view: a Reference "<part>-N", a Detail Folder, two Planes, two Sketches and a
    View element both inside the sheet and at the end of the document. This is the eDrawings/Windows search
    index; SOLIDWORKS does not read it to build the drawing.
    """
    if raw[:1] != b"\x86":
        raise ValueError("unexpected KeyWords prefix")
    body = raw[1:].decode("utf-8")
    view_el = '<View id="0" Name="%s" Description="%s">%s</View>' % (
        _xml_attr(view), _xml_attr(configuration), _xml_attr(model_file))
    feats = []
    if ids.get("detail_folder"):
        n, name = ids["detail_folder"]
        feats.append((str(n), '<Feature id="%s" Name="%s" Type="Detail Folder"/>' % (n, _xml_attr(name))))
    for n, name in ids.get("planes", ()):
        feats.append((str(n), '<Feature id="%s" Name="%s" Type="Plane"/>' % (n, _xml_attr(name))))
    for n, name, typ in ids.get("features", ()):   # other new features (an auxiliary view's View Arrow)
        feats.append((str(n), '<Feature id="%s" Name="%s" Type="%s"/>' % (n, _xml_attr(name), _xml_attr(typ))))
    for fid, el in feats:
        body = _sorted_insert(body, "Feature", el, fid)
    if ids.get("note") is not None and "<Note>" not in body:
        # a view label note (an auxiliary view's "A"): one <Note> element, SOLIDWORKS writes its text as one
        # space, between the last top-level Feature and the first Reference
        at = body.find("<Reference ")
        body = body[:at] + "<Note>%s</Note>" % _xml_attr(ids["note"]) + body[at:]
    if ids.get("reference") is not None:
        n = str(ids["reference"])
        body = _sorted_insert(body, "Reference", '<Reference id="%s" Name="%s" Type="%s-"/>' % (
            n, _xml_attr(instance), _xml_attr(part_title)), n)
    for n, name in ids.get("sketches", ()):
        body = _sorted_insert(body, "Sketch", '<Sketch id="%s" Name="%s" Type="Sketch"/>' % (n, _xml_attr(name)), str(n))
    tag = '<Sheet id="'
    at = 0
    while True:
        at = body.find(tag, at)
        if at < 0:
            raise ValueError("sheet %r not in KeyWords" % sheet)
        head_end = body.find(">", at)
        if ('Name="%s"' % _xml_attr(sheet)) in body[at:head_end]:
            break
        at = head_end
    close = body.find("<id id=", at)
    body = body[:close] + view_el + body[close:]
    end = body.rfind("</Keywords>")
    body = body[:end] + view_el + body[end:]
    return b"\x86" + body.encode("utf-8")


# ---------------------------------------------------------------- Save As with added views
# Cache policy for drawings whose view list changed. "drop" removes the stream (SOLIDWORKS rebuilds it from
# the model on open); "keep" leaves the stream as it was. Set from PC test drwcache-01 (C02-C08).
DROP_ON_ADDED_VIEW = [VBLISTS, "Preview", "PreviewPNG"]
DISPLAYLISTS = "Contents/DisplayLists"
DROP_DISPLAYLISTS = True    # drwcache-01 (2026-12-04): SW 2024 opened all variants, views/dims identical to control


def added_view_payload(raw, replacements, drop_displaylists=None, keep=()):
    """Container bytes for a Save As that added (or deleted) views.

    ``replacements``: {stream name: new body} from the Definition writer (Definition, Header2) and
    keywords_add_view (KeyWords). The view caches are dropped so SOLIDWORKS rebuilds them on open.
    """
    arch = container.parse(raw)
    payload = container.repack(arch, replacements) if replacements else raw
    drop = list(DROP_ON_ADDED_VIEW)
    if DROP_DISPLAYLISTS if drop_displaylists is None else drop_displaylists:
        drop.append(DISPLAYLISTS)
    if KEEP_FOR_CROPPED and has_cropped_view(container.parse(payload).get(DEFINITION)):
        keep = tuple(keep) + (VBLISTS, DISPLAYLISTS)
    drop = [n for n in drop if n not in keep]   # keep: streams a view-op must leave as they were (crop views)
    return drop_streams(payload, drop)


DEFINITION = "Contents/Definition"
KEEP_FOR_CROPPED = True   # drwcrop-e2e-03: a cropped view is drawn from VBLists AND DisplayLists (kept: 12/12 = control;
                          # VBLists only: 12/12 empty); drwprops-e2e-02: a style write that dropped them emptied it too


def has_cropped_view(definition):
    """True when a view of this Definition is cropped: the view holds both a moDetailCircle_c (its crop outline)
    and a moCompDetailCircle_c. A detail view holds only the moCompDetailCircle_c (its circle is in the parent)."""
    if definition is None or b"moCompDetailCircle_c" not in definition:
        return False
    from . import addview
    from .mfc import renumber
    try:
        r = renumber.walk(definition)
        spans = sorted(r.objects[oi][1] for oi, _n, _c in addview.views(r, definition))
    except Exception:            # cannot walk it: keep the caches when a crop may be there (the safe side)
        return b"moDetailCircle_c" in definition
    for i, lo in enumerate(spans):
        hi = spans[i + 1] if i + 1 < len(spans) else len(definition)
        inside = {c for c, o in r.objects.values() if lo <= o < hi}
        if "moDetailCircle_c" in inside and "moCompDetailCircle_c" in inside:
            return True
    return False


def keywords_view_ids(raw, reference_id):
    """SOLIDWORKS's ids and names for one new model/projected view whose component reference gets
    ``reference_id`` in Definition: Reference n, Detail Folder n+1, Plane n+3 and n+5, Sketch n+4 and n+6,
    each name numbered one past the highest of its kind (measured on drw-witness-01 W07, W08, W09)."""
    import re
    body = raw[1:].decode("utf-8")

    def nxt(prefix):
        nums = [int(m.group(1)) for m in re.finditer(r'Name="%s(\d+)"' % re.escape(prefix), body)]
        return max(nums, default=0) + 1
    n, f, p, s = reference_id, nxt("Detail Folder"), nxt("Plane"), nxt("Sketch")
    return {"reference": n, "detail_folder": (n + 1, "Detail Folder%d" % f),
            "planes": [(n + 3, "Plane%d" % p), (n + 5, "Plane%d" % (p + 1))],
            "sketches": [(n + 4, "Sketch%d" % s), (n + 6, "Sketch%d" % (s + 1))]}


def keywords_remove_view(raw, view, ids):
    """KeyWords bytes without one deleted view (``ids`` as for keywords_add_view; W11 witness)."""
    import re
    body = raw[1:].decode("utf-8")
    gone = {str(ids["reference"])}
    if ids.get("detail_folder"):
        gone.add(str(ids["detail_folder"][0]))
    gone |= {str(n) for n, _ in ids.get("planes", ())} | {str(n) for n, _ in ids.get("sketches", ())}
    body = re.sub(r'<(Feature|Reference|Sketch) id="([^"]*)"[^>]*/>',
                  lambda m: "" if m.group(2) in gone else m.group(0), body)
    body = re.sub(r'<View id="0" Name="%s" [^>]*>[^<]*</View>' % re.escape(_xml_attr(view)), "", body)
    return b"\x86" + body.encode("utf-8")


# ---------------------------------------------------------------- docProps/ISolidWorksInformation.xml
INFO = "docProps/ISolidWorksInformation.xml"
_VIEW_LIST = b'<property name="SW-Config-Model-View-Sheet-List"'


def _view_list_span(xml):
    at = xml.find(_VIEW_LIST)
    if at < 0:
        raise ValueError("no SW-Config-Model-View-Sheet-List property")
    s = xml.index(b"<vt:lpstr>", at) + len(b"<vt:lpstr>")
    return s, xml.index(b"</vt:lpstr>", s)


def info_views(xml):
    """[(configuration, flag, model path, view, sheet)] from SW-Config-Model-View-Sheet-List."""
    s, e = _view_list_span(xml)
    text = xml[s:e].decode("utf-8")
    count, rest = text.split(":", 1)
    parts = rest.split("@")[1:]          # rest starts with "@"
    if len(parts) != 5 * int(count) + 1 or parts[0] != "":
        raise ValueError("unexpected view list %r" % text[:80])
    parts = parts[1:]
    return [tuple(parts[i:i + 5]) for i in range(0, len(parts), 5)]


def _info_set(xml, rows):
    from xml.sax.saxutils import escape
    s, e = _view_list_span(xml)
    text = "%d:@" % len(rows) + "".join("@" + "@".join(r) for r in rows)
    return xml[:s] + escape(text).encode("utf-8") + xml[e:]


def info_add_view(xml, configuration, model_path, view, sheet):
    """ISolidWorksInformation.xml with a view appended to SW-Config-Model-View-Sheet-List (W07-W09)."""
    return _info_set(xml, info_views(xml) + [(configuration, "0", model_path, view, sheet)])


def info_remove_view(xml, view, sheet=None):
    rows = [r for r in info_views(xml) if not (r[3] == view and (sheet is None or r[4] == sheet))]
    return _info_set(xml, rows)
