# SPDX-License-Identifier: LGPL-2.1-or-later
"""Delete a revision table on native Save As (Definition, Header2, KeyWords, swXmlContents/Tables).

Measured on runs\\ann-witness-03 T07 against T00 (SOLIDWORKS deleted the revision table, RtPlate-A09 and RT1-A09,
the RT1 sheet also holding a BOM table):
- the table's display object (moDisplayRevisionTable_c, holding moAnnotationTable_c / moRevisionTable_c) leaves the
  sheet's detail folder list (its u16 count down by one), and the sheet's feature moRevisionTableFeat_c ("Revision
  Table1", which points at the moRevisionTable_c) leaves the sheet; the sheet's feature count goes down by one;
- the feature's log entry stays and gets a second stamp "Deleted" (count 1 -> 2), in Definition and in Header2, as
  for a deleted view (delview.py);
- KeyWords loses the table's <Table ... Type="Revision Table"> element; swXmlContents/Tables loses its
  <Table Table_Type="Revision"> element, and the stream goes when no table is left (RtPlate);
- the display caches are dropped (SOLIDWORKS rebuilds them).
Our Definition is SOLIDWORKS's to the byte apart from time stamps; KeyWords and Tables are SOLIDWORKS's apart from
the order SOLIDWORKS writes some View/Note elements in. On by default (SOLIDWORKS opened one, opencheck-ann050):
Preferences "SlddrwDeleteRevisionTable"
(Mod/FreeWorks).
"""

import struct
import time as _time

from ..sldasm import container
from . import addview, caches, delview
from .mfc import insert, renumber, reserialize
from .mfc.walker import WalkError

DEFINITION = "Contents/Definition"
HEADER2 = "Header2"
TABLES = "swXmlContents/Tables"
PARAM = "SlddrwDeleteRevisionTable"
DISPLAY, DATA, FEATURE = "moDisplayRevisionTable_c", "moRevisionTable_c", "moRevisionTableFeat_c"
# kinds the T07 drawings held besides the revision table
VERIFIED = {"balloons", "centerlines", "datum tags", "geometric tolerances", "surface finish symbols", "BOM tables",
            "revision tables"}


class RevisionTableRefused(Exception):
    pass


def delete_on():
    try:
        from .. import params
        return params().GetBool(PARAM, True)
    except Exception:
        return True


def _require(ok, why):
    if not ok:
        raise RevisionTableRefused(why)


def _cstr(d, at):
    if d[at:at + 3] != b"\xff\xfe\xff":
        return None
    n = d[at + 3]
    return d[at + 4:at + 4 + 2 * n].decode("utf-16-le", "replace")


def _names(a, data, o):
    return [_cstr(data, a.body_at[x]) for x in a.subtree(o) if a.name[x] == "moNodeName_c"]


def _log_entry(r, data, name):
    rows = []
    for i, (c, o) in sorted(r.objects.items()):
        if c == "moLogs_c":
            at, nm = delview._log_name(data, o, r.ends[i])
            if nm == name:
                rows.append((o, r.ends[i], 0, nm))
    _require(len(rows) == 1, "the log entry of %s was not found" % name)
    _require(struct.unpack_from("<H", data, rows[0][0] + 2)[0] == 1, "%s was already deleted once" % name)
    return rows


def definition_delete(data, item, when):
    """(new Definition, feature name) without revision table ``item`` (its DetailItemN name)."""
    try:
        r = renumber.walk(data)
    except WalkError as exc:
        raise RevisionTableRefused("deleting a revision table is not saved yet for this drawing (it holds items "
                                   "the native save does not read yet: %s)" % str(exc).split(" at ")[0])
    kinds = [k for k in renumber.unverified(r) if k not in VERIFIED]
    _require(not kinds, "deleting a revision table is not saved yet for a drawing that also has %s (not checked "
                        "against SOLIDWORKS yet)" % ", ".join(kinds))
    a = reserialize.Archive(data, r)
    disps = [o for o, n in a.name.items() if n == DISPLAY and item in _names(a, data, o)]
    _require(len(disps) == 1, "revision table %s is not in the drawing" % item)
    disp = disps[0]
    inner = [x for x in a.subtree(disp) if a.name[x] == DATA]
    _require(len(inner) == 1, "revision table %s is not the measured layout" % item)
    feats = [o for o, n in a.name.items() if n == FEATURE
             and any(k == "obj" and x == inner[0] for _at, k, x in a.children.get(o, []))]
    _require(len(feats) == 1, "the sheet feature of revision table %s was not found" % item)
    feat = feats[0]
    fname = [n for n in _names(a, data, feat) if n]
    _require(len(fname) == 1, "the sheet feature of revision table %s has no name" % item)
    fname = fname[0]
    from .symedit import _list_count
    count_at = _list_count(data, a, r, disp)
    _require(count_at is not None, "revision table %s is not in its sheet's list" % item)
    # nothing else may point into the table or its feature
    gone = set(a.subtree(disp)) | set(a.subtree(feat))
    spans = [(a.tag_at[disp], r.ends[disp]), (a.tag_at[feat], r.ends[feat])]
    for at, idx, kind in r.refs:
        if kind in ("obj", "big") and idx in gone and not any(lo <= at < hi for lo, hi in spans):
            raise RevisionTableRefused("revision table %s is used by another item of the drawing" % item)
    notes = addview._notes(r)
    _require(len(notes.get("sheet_count", ())) == 1, "only single-sheet drawings are measured")
    sheet_at = notes["sheet_count"][0]
    ent = _log_entry(r, data, fname)
    inserts, edits = delview._deleted_stamps(r, data, ent, when)
    edits.append(addview._u16_add(data, sheet_at, -1))
    edits.append((count_at, 2, struct.pack("<H", struct.unpack_from("<H", data, count_at)[0] - 1)))
    for lo, hi in spans:
        inserts.append(dict(offset=lo, replace=hi - lo, block=b"", sites=[], host={}))
    try:
        out = insert.rebuild(data, r, inserts, edits)
        renumber.walk(out)
    except Exception as exc:
        raise RevisionTableRefused("the revision table delete did not read back (%s)" % exc)
    return out, fname


def header2_delete(header2, fname, when):
    r = renumber.walk_header2(header2)
    ent = _log_entry(r, header2, fname)
    inserts, edits = delview._deleted_stamps(r, header2, ent, when)
    out = insert.rebuild(header2, r, inserts, edits)
    renumber.walk_header2(out)
    return out


def _cut_element(body, start_key, end_key=b"</Table>"):
    """body without the one element that starts with start_key (through its end_key); None when not exactly one."""
    i = body.find(start_key)
    if i < 0 or body.find(start_key, i + 1) >= 0:
        return None
    j = body.find(end_key, i)
    if j < 0:
        return None
    return body[:i] + body[j + len(end_key):]


def keywords_delete(raw, fname):
    if raw is None:
        return None
    key = ('Name="%s" Type="Revision Table">' % fname).encode("utf-8")
    i = raw.find(key)
    _require(i >= 0 and raw.find(key, i + 1) < 0, "KeyWords does not list %s once" % fname)
    start = raw.rfind(b"<Table id=", 0, i)
    _require(start >= 0 and b">" not in raw[start:i], "KeyWords does not list %s as measured" % fname)
    end = raw.find(b"</Table>", i)
    _require(end >= 0, "KeyWords does not list %s as measured" % fname)
    return raw[:start] + raw[end + len(b"</Table>"):]


def tables_delete(raw):
    """swXmlContents/Tables without its revision table; None when no table is left (the stream goes)."""
    if raw is None:
        return None
    key = b'<Table Table_Type="Revision"'
    out = _cut_element(raw, key)
    _require(out is not None, "the table list does not hold one revision table")
    return None if b"<Table " not in out else out


def delete(raw, item, when=None):
    """Bytes of the .slddrw ``raw`` without revision table ``item`` (DetailItemN), as SOLIDWORKS stores it."""
    when = int(_time.time()) if when is None else int(when)
    arch = container.parse(raw)
    definition, fname = definition_delete(arch.get(DEFINITION), item, when)
    repl = {DEFINITION: definition}
    if arch.get(HEADER2) is not None:
        try:
            repl[HEADER2] = header2_delete(arch.get(HEADER2), fname, when)
        except RevisionTableRefused:
            raise
        except Exception as exc:
            raise RevisionTableRefused("Header2 did not take the delete (%s)" % exc)
    kw = keywords_delete(arch.get(caches.KEYWORDS), fname)
    if kw is not None:
        repl[caches.KEYWORDS] = kw
    drop = []
    if arch.get(TABLES) is not None:
        t = tables_delete(arch.get(TABLES))
        if t is None:
            drop.append(TABLES)
        else:
            repl[TABLES] = t
    out = caches.added_view_payload(raw, repl)
    return caches.drop_streams(out, drop) if drop else out
