# SPDX-License-Identifier: LGPL-2.1-or-later
"""Delete an Alternate Position view (moOverlayView) on native Save As.

Measured on drwaltpos-w01 W64 (SOLIDWORKS 2024 deleted "Alternate Position1" on W60 and W61):
- the moOverlayView object (with its sketches, planes, property holders) leaves its parent view's feature list
  (the parent's u16 feature count goes down by one);
- its six log entries (Detail FolderN, the view, Plane, Sketch, Plane, Sketch) stay and each gets a second stamp
  "Deleted", in Definition and in Header2 (as a deleted model view, delview.py);
- KeyWords loses the view's Feature/Sketch entries, its component Reference and its <View> entries; the display
  and view caches are dropped (SOLIDWORKS rebuilds them).
SOLIDWORKS also folds the drawing's second configuration reference ("<title>$$1") into the first one. That
reference is left as it is here: it is the assembly's own data, which SOLIDWORKS reads with or without a view
using it. drwaltdel-e2e-01 is the SOLIDWORKS check of that choice.
"""

import re
import struct
import time as _time

from ..sldasm import container
from . import caches, delview
from .mfc import insert, renumber

DEFINITION = "Contents/Definition"
HEADER2 = "Header2"
ENABLED = False      # on after drwaltdel-e2e-01 passes in SOLIDWORKS


class AltDeleteError(ValueError):
    pass


def _require(ok, why):
    if not ok:
        raise AltDeleteError(why)


def _view_name(r, data, oi):
    """The overlay's own name (its moNodeName_c CString)."""
    at, end = r.objects[oi][1], r.ends[oi]
    m = re.search(rb"\xff\xfe\xff(.)", data[at:end], re.S)
    _require(m is not None, "alternate view name not found")
    n = m.group(1)[0]
    s = at + m.end()
    return data[s:s + 2 * n].decode("utf-16-le")


def definition_delete(definition, view, when):
    try:
        r = renumber.walk(definition)
    except Exception as e:
        raise AltDeleteError("drawing layout not supported yet (%s)" % e)
    overlays = [oi for oi, (c, _o) in r.objects.items() if c == "moOverlayView"]
    ent = delview._log_entries(r, definition, view)
    oi = None
    for cand in overlays:
        at, end = r.objects[cand][1], r.ends[cand]
        if ("\xff\xfe\xff" and view.encode("utf-16-le")) in definition[at:end]:
            oi = cand if oi is None else -1
    _require(oi is not None and oi != -1, "Alternate Position view %r not found" % view)
    at, end = r.objects[oi][1], r.ends[oi]
    # the parent's feature count: the last "view_feature_count" note before the overlay, in the view holding it
    counts = [p for key, p, _own in r.notes if key == "view_feature_count" and p < at]
    _require(counts, "the parent view's feature list was not found")
    c_at = max(counts)
    n = struct.unpack_from("<H", definition, c_at)[0]   # the note is taken just before the count
    _require(1 <= n < 64, "the parent view's feature count is not the measured layout")
    # moComponentPropertyHolder counts 3 map entries that no tag carries (grammar_more: r.count += 3); they
    # leave with the overlay, so every later reference moves down by them too
    known = {oi2 for oi2 in r.objects} | {i - 1 for a, _n, i in r.trace if definition[a:a + 2] == b"\xff\xff"}
    inside = sorted(i for i, (_c, o) in r.objects.items() if at <= o < end)
    phantom = [i for i in range(inside[0], inside[-1] + 1) if i not in known]
    r.trace = list(r.trace) + [(at + 2, "*counted*", i) for i in phantom]
    inserts, edits = delview._deleted_stamps(r, definition, ent, when)
    inserts.append(dict(offset=at, replace=end - at, block=b"", sites=[], host={}))
    edits.append((c_at, 2, struct.pack("<H", n - 1)))
    try:
        out = insert.rebuild(definition, r, inserts, edits)
    except Exception as e:
        raise AltDeleteError("%s is still used by another object (%s)" % (view, e))
    renumber.walk(out)
    return out, ent


def header2_delete(header2, view, when):
    """Header2's copy of the logs gets the same "Deleted" stamps. W60/W61 as saved keep only the first four of
    the view's six log entries there (the last plane and sketch were never copied); those present are stamped."""
    r = renumber.walk_header2(header2)
    rows = []
    for i, (c, o) in sorted(r.objects.items()):
        if c == "moLogs_c":
            e = r.ends[i]
            at, name = delview._log_name(header2, o, e)
            rows.append((o, e, struct.unpack_from("<I", header2, at - 4)[0], name))
    k = [i for i, row in enumerate(rows) if row[3] == view]
    _require(len(k) == 1 and k[0] >= 1, "the Header2 log entries of %s were not found" % view)
    ent = rows[k[0] - 1:k[0] + 5]
    for (o, _e, _n, name), kind in zip(ent, delview.LOG_KINDS):
        _require(kind is None or name.startswith(kind), "the Header2 log entries of %s are not the measured layout" % view)
        _require(struct.unpack_from("<H", header2, o + 2)[0] == 1, "%s was already deleted once" % name)
    inserts, edits = delview._deleted_stamps(r, header2, ent, when)
    out = insert.rebuild(header2, r, inserts, edits)
    renumber.walk_header2(out)
    return out


def keywords_delete(raw, view, ent, reference=None):
    body = raw[1:].decode("utf-8")
    gone = {str(e[2]) for e in ent}
    body = re.sub(r'<(Feature|Sketch) id="([^"]*)"[^>]*/>', lambda m: "" if m.group(2) in gone else m.group(0), body)
    if reference:
        body = re.sub(r'<Reference id="[^"]*" Name="%s" [^>]*/>' % re.escape(reference), "", body)
    else:   # the view's component reference is numbered just before its detail folder (W60/W61: 23, then 24..29)
        body = re.sub(r'<Reference id="%d" [^>]*/>' % (ent[0][2] - 1), "", body)
    body = re.sub(r'<View id="[^"]*" Name="%s" [^>]*>[^<]*</View>' % re.escape(caches._xml_attr(view)), "", body)
    return b"\x86" + body.encode("utf-8")


def delete_alternate(raw, view, reference=None, when=None):
    """Bytes of the .slddrw ``raw`` without Alternate Position view ``view``. ``reference``: the alternate
    view's component reference name in KeyWords (e.g. "ALT-ASM-3"), removed with it; by default the one numbered
    just before the view's detail folder."""
    when = int(_time.time()) if when is None else int(when)
    arch = container.parse(raw)
    definition, ent = definition_delete(arch.get(DEFINITION), view, when)
    repl = {DEFINITION: definition,
            HEADER2: header2_delete(arch.get(HEADER2), view, when),
            caches.KEYWORDS: keywords_delete(arch.get(caches.KEYWORDS), view, ent, reference)}
    info = arch.get(caches.INFO)
    if info is not None:
        try:
            repl[caches.INFO] = caches.info_remove_view(info, view)
        except ValueError:
            pass
    return caches.added_view_payload(raw, repl)
