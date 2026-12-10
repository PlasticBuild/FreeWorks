# SPDX-License-Identifier: LGPL-2.1-or-later
"""Drawing dimension text (prefix, suffix, above, below, override) in a SOLIDWORKS drawing (0.5.0).

Measured on runs\\drw-dimtext-01 (SOLIDWORKS 2024: RtPlate and MkPin L05-ref-dims bases, T00 resave and T01-T09
SetText edits; every T drawing re-read by SOLIDWORKS: GetText of each part).  For each displayed dimension
Contents/Definition holds the text parts twice, in this order of four MFC CStrings:

  prefix, suffix, above, below
  1. in the display object, right after the bytes 01 00 01 00 00 00;
  2. in its moDimBackupDef_c record (u32 1, the value, u16 0, the four parts, u32 0, the shown text).

The shown text is " " + prefix + value + suffix + " " (value as displayed, e.g. 4.72, 0.39); with text above or
below the value it is [above CRLF] prefix + value + suffix [CRLF below], without the spaces.  The prefix holds
SOLIDWORKS' own symbol for diameters (<MOD-DIAM>) and radii (R): a prefix set by the user replaces it (T09).
Overriding the whole text (SetText all, T04 "25", T05 "APPROX <DIM>") stores the text as the prefix and clears
the "show the value" bit (0x04 of the byte before 04 00 80 after 02 00 02 00); the shown text is then
" " + text + " ", stored as typed.  Any edit sets the "text changed" byte (after ...f0 bf 01 00 01 00 xx 41|43 e2)
from e0 to f0.  Contents/PMISemanticDataDB keeps the text of the dimension's row (cadText = its name) as
dimText: [above CRLF] prefix <DIM> suffix [CRLF below] (override: the text as typed).

Everything else SOLIDWORKS changed between T00 and each T drawing is its own session state (a save counter at
2718, object counters, a 0 / 0.016 double, the KeyWords view order) and is left as it is.  The rendered text in
Contents/DisplayLists is SOLIDWORKS' cache and is not rewritten.
"""
import re
import struct

CSTRING = b"\xff\xfe\xff"
PARTS = ("prefix", "suffix", "above", "below")
_DISPLAY_LEAD = b"\x01\x00\x01\x00\x00\x00"
_CHANGED = re.compile(rb"\xff\xff\xff\xff\x00{10}\xf0\xbf\x01\x00\x01\x00.[\x41\x43]\xe2([\xe0\xf0])", re.S)
_SHOW = re.compile(rb"\x02\x00\x02\x00(.)\x04\x00\x80", re.S)
_SHOW_BIT = 0x04


class DimTextRefused(ValueError):
    pass


def cstring_at(data, pos):
    """(text, end) for the MFC unicode CString at pos, or None."""
    if data[pos:pos + 3] != CSTRING or pos + 4 > len(data):
        return None
    p, n = pos + 4, data[pos + 3]
    if n == 0xFF:
        if p + 2 > len(data):
            return None
        n, p = struct.unpack_from("<H", data, p)[0], p + 2
    raw = data[p:p + 2 * n]
    if len(raw) != 2 * n:
        return None
    try:
        return raw.decode("utf-16-le"), p + 2 * n
    except UnicodeDecodeError:
        return None


def cstring_bytes(text):
    enc = text.encode("utf-16-le")
    n = len(enc) // 2
    if n >= 0xFFFF:
        raise DimTextRefused("text too long")
    return CSTRING + (bytes((n,)) if n < 0xFF else b"\xff" + struct.pack("<H", n)) + enc


def _quad(data, pos):
    """(four texts, end) of the four CStrings at pos, or None."""
    out = []
    for _ in PARTS:
        got = cstring_at(data, pos)
        if got is None:
            return None
        out.append(got[0])
        pos = got[1]
    return tuple(out), pos


def backup_parts(data, body):
    """The text parts of the moDimBackupDef_c body at `body` (offset of its u32 1):
    {"value", "prefix", "suffix", "above", "below", "text", "spans": {part: (start, end)}}, or None."""
    if data[body:body + 4] != b"\x01\x00\x00\x00" or data[body + 12:body + 14] != b"\x00\x00":
        return None
    out = {"value": struct.unpack_from("<d", data, body + 4)[0], "spans": {}}
    p = body + 14
    for name in PARTS:
        got = cstring_at(data, p)
        if got is None:
            return None
        out[name], end = got
        out["spans"][name] = (p, end)
        p = end
    if data[p:p + 4] != b"\x00\x00\x00\x00":
        return None
    got = cstring_at(data, p + 4)
    if got is None:
        return None
    out["text"], end = got
    out["spans"]["text"] = (p + 4, end)
    return out


def _find_backup(data, start, end):
    """Body offset of the first moDimBackupDef_c record in data[start:end] whose text parts parse (declared form:
    after the class name; referenced form: 0x80nn tag then u32 1), or None."""
    from .dims import BACKUP
    cands = []
    at = data.find(BACKUP, start, end)
    if at != -1:
        cands.append(at + len(BACKUP))
    for i in range(start, max(start, end - 20)):
        if data[i + 1] & 0x80 and data[i + 2:i + 6] == b"\x01\x00\x00\x00" and data[i + 14:i + 16] == b"\x00\x00" \
                and data[i + 16:i + 19] == CSTRING:
            cands.append(i + 2)
    for body in sorted(set(cands)):
        if backup_parts(data, body) is not None:
            return body
    return None


def _one(found, what, at):
    if len(found) != 1:
        raise DimTextRefused("dimension at %d: %s found %d times (not the measured layout)" % (at, what, len(found)))
    return found[0]


def _layout(data, head, body, parts):
    """Offsets of the display copy of the parts, the "text changed" byte and the "show the value" byte."""
    want = tuple(parts[k] for k in PARTS)
    quads = []
    p = data.find(_DISPLAY_LEAD + CSTRING, head, body)
    while p != -1:
        got = _quad(data, p + len(_DISPLAY_LEAD))
        if got is not None and got[0] == want:
            quads.append((p + len(_DISPLAY_LEAD), got[1]))
        p = data.find(_DISPLAY_LEAD + CSTRING, p + 1, body)
    start, end = _one(quads, "the display copy of the text", head)
    changed = _one([m.start(1) for m in _CHANGED.finditer(data, end, body)], "the text-changed flag", head)
    show = _one([m.start(1) for m in _SHOW.finditer(data, end, body)], "the show-value flag", head)
    return start, end, changed, show


def read_texts(definition, keywords=None):
    """[{name, view, value, prefix, suffix, above, below, text, show_value, changed, spans, head, body}] for every
    dimension display object, in file order.  Names and views as slddrw_dims.dims reads them; for a dimension it
    leaves out (one with a suffix or text above / below), the name is read the same way here."""
    from . import dims
    known = {d["offset"]: d for d in dims.read_dimensions(definition, keywords)}
    starts = []
    if keywords:
        starts = dims._view_starts(definition, [v for _, vs in dims._views(keywords) for v in vs])
    heads = dims.find_heads(definition)
    rows = []
    for i, (mark, tag_end) in enumerate(heads):
        cls, _ref = dims._class_before(definition, tag_end)
        if cls is not None and not dims.DIM_CLASS.search(cls.encode()):
            continue
        nxt = heads[i + 1][1] - 40 if i + 1 < len(heads) else len(definition)
        body = _find_backup(definition, mark + 28, nxt)
        if body is None:
            raise DimTextRefused("dimension at %d: its text record is not the measured layout" % tag_end)
        parts = backup_parts(definition, body)
        d = known.get(tag_end)
        if d is not None:
            name, view = d["name"], d["view"]
        else:
            name = dims._names(definition, mark + 28, body)[0]
            view = max(((at, v) for at, v in starts if at < mark), default=(0, None))[1]
        quad, quad_end, changed, show = _layout(definition, tag_end, body, parts)
        parts["spans"]["display"] = (quad, quad_end)
        parts.update(name=name, view=view, head=tag_end, body=body,
                     show_value=bool(definition[show] & _SHOW_BIT), changed=definition[changed] == 0xF0)
        rows.append(parts)
    return rows


def _core(row):
    """(the value as shown) from the stored shown text and parts."""
    text, pre, suf = row["text"], row["prefix"], row["suffix"]
    if not row["show_value"]:
        raise DimTextRefused("dimension %s: its whole text is overridden; set the text as a whole" % row["name"])
    if row["above"] or row["below"]:
        lines = text.split("\r\n")
        need = 1 + bool(row["above"]) + bool(row["below"])
        if len(lines) != need:
            raise DimTextRefused("dimension %s: shown text is not the measured layout" % row["name"])
        core = lines[1 if row["above"] else 0]
    else:
        if not (len(text) >= 2 and text[0] == " " and text[-1] == " "):
            raise DimTextRefused("dimension %s: shown text is not the measured layout" % row["name"])
        core = text[1:-1]
    if not (core.startswith(pre) and core.endswith(suf) and len(core) >= len(pre) + len(suf)):
        raise DimTextRefused("dimension %s: shown text does not hold its prefix and suffix" % row["name"])
    return core[len(pre):len(core) - len(suf)]


def shown_text(prefix, value, suffix, above, below, show_value=True):
    core = prefix + (value if show_value else "") + suffix
    if show_value and (above or below):
        return (above + "\r\n" if above else "") + core + ("\r\n" + below if below else "")
    return " " + core + " "


def pmi_text(prefix, suffix, above, below, show_value=True):
    if not show_value:
        return prefix
    return (above + "\r\n" if above else "") + prefix + "<DIM>" + suffix + ("\r\n" + below if below else "")


def _pick(rows, name, view):
    hits = [r for r in rows if r["name"] == name and (view is None or r["view"] == view)]
    if len(hits) != 1:
        raise DimTextRefused("dimension %s%s: found %d" % (name, " in " + view if view else "", len(hits)))
    return hits[0]


def plan_edit(definition, keywords, name, view=None, **parts):
    """Check an edit of dimension `name` (prefix=, suffix=, above=, below=, or text= for the whole text) and return
    (the dimension's current row, the new parts, show_value).  Parts not given keep their value."""
    row = _pick(read_texts(definition, keywords), name, view)
    for key, value in parts.items():
        if key not in PARTS + ("text",):
            raise DimTextRefused("unknown dimension text part %r" % key)
        if not isinstance(value, str) or "\r" in value or "\n" in value:
            raise DimTextRefused("dimension text parts are one line of text")
    if "text" in parts:
        if set(parts) != {"text"} or not parts["text"]:
            raise DimTextRefused("the whole text is set on its own (measured: T04, T05)")
        if row["suffix"] or row["above"] or row["below"]:
            raise DimTextRefused("overriding a dimension that has a suffix or text above / below is not measured")
        return row, {"prefix": parts["text"], "suffix": "", "above": "", "below": ""}, False
    new = {k: parts.get(k, row[k]) for k in PARTS}
    _core(row)          # refuses an overridden dimension (its value is not in its shown text)
    return row, new, True


def write_texts(definition, pmi, keywords, name, view=None, **parts):
    """(new Contents/Definition, new Contents/PMISemanticDataDB or None) with dimension `name`'s text parts set.
    pmi may be None (a drawing without semantic rows): then only the Definition changes."""
    row, new, show = plan_edit(definition, keywords, name, view, **parts)
    value = _core(row) if row["show_value"] else ""
    text = shown_text(new["prefix"], value, new["suffix"], new["above"], new["below"], show)
    edits = [(*row["spans"]["display"], b"".join(cstring_bytes(new[k]) for k in PARTS)),
             (row["spans"]["prefix"][0], row["spans"]["below"][1], b"".join(cstring_bytes(new[k]) for k in PARTS)),
             (*row["spans"]["text"], cstring_bytes(text))]
    _, _, changed, show_at = _layout(definition, row["head"], row["body"], row)
    flag = definition[show_at] | _SHOW_BIT if show else definition[show_at] & ~_SHOW_BIT
    edits += [(changed, changed + 1, b"\xf0"), (show_at, show_at + 1, bytes((flag,)))]
    out = bytearray(definition)
    for start, end, data in sorted(edits, reverse=True):
        out[start:end] = data
    out = bytes(out)
    again = _pick(read_texts(out, keywords), name, view)
    if (any(again[k] != new[k] for k in PARTS) or again["text"] != text or again["show_value"] != show
            or not again["changed"]):
        raise DimTextRefused("dimension %s: the new text did not read back" % name)
    return out, (_pmi_edit(pmi, row["name"], pmi_text(new["prefix"], new["suffix"], new["above"], new["below"], show))
                 if pmi is not None else None)


def _msgpack_str(raw):
    n = len(raw)
    if n < 32:
        return bytes((0xA0 | n,)) + raw
    if n < 256:
        return b"\xd9" + bytes((n,)) + raw
    return b"\xda" + struct.pack(">H", n) + raw


def _pmi_edit(pmi, name, text):
    """The semantic database with the dimText of the row whose cadText is `name` set to text."""
    from swfiles.native_patterned_pmi import _database, read_hash_rows
    rows = read_hash_rows(pmi)
    mine = [i for i, (_, r) in enumerate(rows) if b"\xa7cadText" + _msgpack_str(name.encode()) in r]
    if len(mine) != 1:
        raise DimTextRefused("semantic row of dimension %s: found %d" % (name, len(mine)))
    key, row = rows[mine[0]]
    m = list(re.finditer(rb"\xa7dimText(?:[\xa0-\xbf]|\xd9.|\xda..)", row, re.S))
    if len(m) != 1:
        raise DimTextRefused("semantic row of dimension %s: its text field is not the measured layout" % name)
    head = row[m[0].end() - (len(m[0].group()) - 8):m[0].end()]
    n = head[0] & 0x1F if head[0] >= 0xA0 and head[0] <= 0xBF else (head[1] if head[0] == 0xD9
                                                                       else struct.unpack(">H", head[1:3])[0])
    start, end = m[0].start() + 8, m[0].end() + n
    row = row[:start] + _msgpack_str(text.encode("utf-8")) + row[end:]
    rows[mine[0]] = (key, row)
    out = _database(tuple(rows))
    return pmi[:4096] + out[4096:]


def write_texts_bytes(drawing_bytes, name, view=None, **parts):
    """The whole .SLDDRW with dimension `name`'s text parts set (Definition and semantic rows; every other stream
    keeps its packed bytes).  The result is re-read and checked."""
    from swfiles.sldasm import container
    arch = container.parse(drawing_bytes)
    kw = arch.get("swXmlContents/KeyWords")
    pmi = arch.get("Contents/PMISemanticDataDB") if "Contents/PMISemanticDataDB" in arch.streams else None
    definition, new_pmi = write_texts(arch.get("Contents/Definition"), pmi, kw, name, view, **parts)
    changes = {"Contents/Definition": definition}
    if new_pmi is not None:
        changes["Contents/PMISemanticDataDB"] = new_pmi
    out = container.repack(arch, changes)
    again = container.parse(out)
    if again.get("Contents/Definition") != definition:
        raise DimTextRefused("the drawing did not read back")
    return out
