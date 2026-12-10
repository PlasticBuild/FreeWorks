# SPDX-License-Identifier: LGPL-2.1-or-later
"""Delete a drawing view on native Save As (Contents/Definition, Header2, KeyWords, document properties).

Measured on drw-witness-03 W11 (SOLIDWORKS 2024 deleted Drawing View4, the Isometric view, on five drawings):
- the view object (moAbsoluteView or moUnfoldedView with everything it owns) leaves the sheet;
- its six log entries (Detail FolderN, the view, Plane, Sketch, Plane, Sketch) stay and each gets a second
  stamp "Deleted" (count 1 -> 2), in Definition and in Header2;
- the sheet's feature count goes down by one, and the part's title handle counts one view less;
- KeyWords loses the view's Feature/Reference/Sketch/View entries; the display and view caches are dropped.
Rebuilding W11 from W00 this way matches SOLIDWORKS's stream to the byte except time stamps, counters
SOLIDWORKS recounts on every save, and a cached window box in moHeader_c.
A view another object refers to (a projected view's parent) is refused: delete its projected views first.
"""

import re
import struct
import time as _time

from ..sldasm import container
from . import addview, caches
from .mfc import insert, renumber

DEFINITION = "Contents/Definition"
HEADER2 = "Header2"
DELETED = "Deleted"
LOG_KINDS = ("Detail Folder", None, "Plane", "Sketch", "Plane", "Sketch")


class DeleteViewError(ValueError):
    pass


def _require(ok, why):
    if not ok:
        raise DeleteViewError(why)


def _cs(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16le")


def _log_name(data, o, e):
    m = list(re.finditer(rb"\xff\xfe\xff(.)", data[o:e], re.S))[-1]
    n = m.group(1)[0]
    return o + m.start(), data[o + m.end():o + m.end() + 2 * n].decode("utf-16le")


def _log_entries(r, data, view):
    """[(offset, end, id, name)] of the view's six log entries."""
    logs = [(o, r.ends[i]) for i, (c, o) in sorted(r.objects.items()) if c == "moLogs_c"]
    rows = []
    for o, e in logs:
        at, name = _log_name(data, o, e)
        rows.append((o, e, struct.unpack_from("<I", data, at - 4)[0], name))
    k = [i for i, row in enumerate(rows) if row[3] == view]
    _require(len(k) == 1 and k[0] >= 1 and k[0] + 5 <= len(rows), "the log entries of %s were not found" % view)
    ent = rows[k[0] - 1:k[0] + 5]
    for (o, e, n, name), kind in zip(ent, LOG_KINDS):
        _require(kind is None or name.startswith(kind), "the log entries of %s are not the measured layout" % view)
        _require(struct.unpack_from("<H", data, o + 2)[0] == 1, "%s was already deleted once" % name)
    return ent


def _deleted_stamps(r, data, ent, when):
    inserts, edits = [], []
    for o, e, _n, name in ent:
        at, _ = _log_name(data, o, e)
        edits.append((o + 2, 2, struct.pack("<H", 2)))
        blk = b"\0\0" + struct.pack("<HII", 2, 0, when) + _cs(DELETED)
        inserts.append(dict(offset=at - 4, block=blk, sites=[(0, "class:moStamp_c")], host={}))
    return inserts, edits


def _title_count(r, data, part_title_handle):
    """Offset of the u32 view count in the part's title handle (MkPin: 4 views -> 3 after a delete)."""
    o, e = r.objects[part_title_handle][1], r.ends[part_title_handle]
    m = re.compile(rb"\xff\xfe\xff(.)", re.S).search(data, o, e)
    p = m.end() + 2 * m.group(1)[0]                      # after the title
    p += 3 + 4                                           # u16, u8, time
    for _ in range(3):                                   # three empty CStrings
        _require(data[p:p + 4] == b"\xff\xfe\xff\x00", "part title handle is not the measured layout")
        p += 4
    p += 2 + 4                                           # u8, u8, time
    return p


def definition_delete_view(definition, view, when):
    try:
        r = renumber.walk(definition)
    except Exception as e:
        raise DeleteViewError("drawing layout not supported yet (%s)" % e)
    from .addnote import unchecked_layout
    why = unchecked_layout(r)
    _require(why is None, "views are not deleted yet on drawings with %s" % why)
    notes = addview._notes(r)
    _require(len(notes.get("sheet_count", ())) == 1, "only single-sheet drawings are measured")
    vs = addview.views(r, definition)
    match = [(oi, c) for oi, n, c in vs if n == view]
    _require(len(match) == 1, "view %r not found" % view)
    oi, _cls = match[0]
    _require(len(vs) > 1, "the last view of a sheet is not deleted natively")
    at, end = r.objects[oi][1], r.ends[oi]
    ent = _log_entries(r, definition, view)
    inserts, edits = _deleted_stamps(r, definition, ent, when)
    inserts.append(dict(offset=at, replace=end - at, block=b"", sites=[], host={}))
    edits.append(addview._u16_add(definition, notes["sheet_count"][0], -1))
    # the part's title handle counts the views that show the part
    parts = list({e[3]: e for e in getattr(r, "ext", ()) if e[1] == 2}.values())   # one per title handle
    if len(parts) > 1:
        body = definition[at:end]
        parts = [e for e in parts if ((addview._handle_text(r, definition, e[3]) or "\0") + "-").encode("utf-16le") in body]
    _require(len(parts) == 1, "the part shown in %s was not found" % view)
    title = addview._handle_text(r, definition, parts[0][3])
    tc = _title_count(r, definition, parts[0][3])
    n = struct.unpack_from("<I", definition, tc)[0]
    _require(1 <= n <= len(vs), "the part's view count is not the measured layout")
    edits.append((tc, 4, struct.pack("<I", n - 1)))
    try:
        out = insert.rebuild(definition, r, inserts, edits)
    except Exception as e:
        raise DeleteViewError("%s is still used by another object (%s); delete its projected views first" % (view, e))
    renumber.walk(out)
    ids = {"reference": ent[1][2], "detail_folder": (ent[0][2], ent[0][3]),
           "planes": [(ent[2][2], ent[2][3]), (ent[4][2], ent[4][3])],
           "sketches": [(ent[3][2], ent[3][3]), (ent[5][2], ent[5][3])]}
    return out, ids, title, n


def header2_delete_view(header2, view, when, title=None, views_before=None):
    r = renumber.walk_header2(header2)
    ent = _log_entries(r, header2, view)
    inserts, edits = _deleted_stamps(r, header2, ent, when)
    if title is not None:   # Header2 keeps a copy of the part's title handle with the same view count
        hits = []
        for oi, (c, o) in r.objects.items():
            if c == "moCStringHandle_c" and addview._handle_text(r, header2, oi) == title:
                try:
                    tc = _title_count(r, header2, oi)
                except (DeleteViewError, AttributeError, struct.error):
                    continue
                if struct.unpack_from("<I", header2, tc)[0] == views_before:
                    hits.append(tc)
        _require(len(hits) <= 1, "Header2 holds more than one view count for %s" % title)
        for tc in hits:
            edits.append((tc, 4, struct.pack("<I", views_before - 1)))
    out = insert.rebuild(header2, r, inserts, edits)
    renumber.walk_header2(out)
    return out


def delete_view(raw, view, when=None):
    """Bytes of the .slddrw ``raw`` without view ``view`` (stored as SOLIDWORKS does when you delete it)."""
    when = int(_time.time()) if when is None else int(when)
    arch = container.parse(raw)
    definition, ids, title, count = definition_delete_view(arch.get(DEFINITION), view, when)
    repl = {DEFINITION: definition, HEADER2: header2_delete_view(arch.get(HEADER2), view, when, title, count),
            caches.KEYWORDS: caches.keywords_remove_view(arch.get(caches.KEYWORDS), view, ids)}
    info = arch.get(caches.INFO)
    if info is not None:
        repl[caches.INFO] = caches.info_remove_view(info, view)
    return caches.added_view_payload(raw, repl)
