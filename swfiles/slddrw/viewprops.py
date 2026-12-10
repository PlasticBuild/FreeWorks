# SPDX-License-Identifier: LGPL-2.1-or-later
"""View display style and tangent-edge display written natively to a .slddrw (EXPERIMENTAL SCAFFOLD, off by
default).

SOLIDWORKS's own saves of each property edit (drw-witness-07, four ladder parts: W32 HLR, W33 HLV, W34 shaded,
W35 shaded with edges, W36 wireframe, W37 iso shaded, W38/W39 tangent edges hidden / with font) are measured
into a field table (tools/build_view_props.py, data/viewprops_w07.json):
    {"display": {"fields": [field...], "values": {style: [hex per field]}}, "tangent": {...}}
A field is a host object of the view (class, n-th of that class inside the view's span) and a byte range in
its body. Every field gets the value of the asked style; a field whose current bytes are not one of the
measured styles' values is a state nobody measured and the write refuses.
View scale (writer.plan_layout) and view renames (labeledit.rename_view) already have writers; drw-witness-07
W30/W31/W40/W41 recheck those on the L03 drawings.
NOT DONE YET: the table is built when the witness results arrive; until a drw-e2e run shows SOLIDWORKS opening
our saves 0/0, ENABLED stays False and every call refuses."""
import json
import struct
from pathlib import Path

from ..sldasm import container
from . import addview, caches
from .mfc import renumber

ENABLED = False                 # off by default (coordinator 12-04 14:49Z)
TANGENT = False                 # tangent edges: also off until drwprops-w03 is measured and an e2e passes
TABLE = Path(__file__).with_name("data") / "viewprops_w07.json"
DISPLAY_STYLES = ("hlr", "hlv", "shaded", "shaded_edges", "wireframe")
TANGENT_MODES = ("visible", "hidden", "fonted")
DEFINITION = "Contents/Definition"


class ViewPropsError(Exception):
    pass


def load_table(path=None):
    p = Path(path or TABLE)
    if not p.exists():
        raise ViewPropsError("view display properties are not measured yet (no %s)" % p.name)
    return json.load(open(p))


def view_span(r, d, view_name):
    vs = addview.views(r, d)
    hit = [oi for oi, n, _c in vs if n == view_name]
    if len(hit) != 1:
        raise ViewPropsError("view %r not found" % view_name)
    lo = r.objects[hit[0]][1]
    later = [r.objects[oi][1] for oi, _n, _c in vs if r.objects[oi][1] > lo]
    return lo, min(later, default=len(d))


def field_offsets(r, d, view_name, fields):
    """Stream offset of every field: [class, n inside the view span, rel in body, size]."""
    lo, hi = view_span(r, d, view_name)
    inside = {}
    for oi, (c, o) in sorted(r.objects.items(), key=lambda kv: kv[1][1]):
        if lo <= o < hi:
            inside.setdefault(c, []).append(o)
    out = []
    for cls, n, rel, size in fields:
        lst = inside.get(cls, [])
        if n >= len(lst):
            raise ViewPropsError("view %r has no %s #%d" % (view_name, cls, n))
        at = lst[n]
        body = at + (6 + struct.unpack_from("<H", d, at + 4)[0] if d[at:at + 2] == b"\xff\xff" else 2)
        out.append((body + rel, size))
    return out


STATE_MARK = "Display State".encode("utf-16-le")


def style_offsets(r, d, view_name):
    """Stream offsets of the display style byte and the shaded byte of ``view_name``, found from its display state
    name instead of a fixed place: the view's own moUnitComponent_c holds the CString "...Display State N", then
    01, u32 0, three slots (01 + u16 reference, or 00), a u32, the style byte (0 wireframe, 1 HLV, 2 HLR,
    3 shaded) and, 6 bytes on, the shaded flag. On drw-witness-07 / drwprops-e2e-01 this lands exactly on the
    measured +558/+564 of uc #1; on other drawings uc #1 is a different record and +558 is not the style.
    Projected views that follow their parent's style have no such record (ViewPropsError)."""
    lo, hi = view_span(r, d, view_name)
    objs = sorted(r.objects.values(), key=lambda co: co[1])
    found = []
    for k, (c, o) in enumerate(objs):
        if c != "moUnitComponent_c" or not lo <= o < hi:
            continue
        end = objs[k + 1][1] if k + 1 < len(objs) else len(d)
        i = d.find(STATE_MARK, o, end)
        j = d.rfind(b"\xff\xfe\xff", o, i) if i >= 0 else -1
        if j < 0:
            continue
        p = j + 4 + 2 * d[j + 3]
        if d[p:p + 5] != b"\x01\0\0\0\0":
            continue
        p += 5
        for _ in range(3):
            if d[p] == 1:
                p += 3
            elif d[p] == 0:
                p += 1
            else:
                break
        else:
            s = p + 4
            if d[s] <= 3 and d[s + 1:s + 4] == b"\0\0\0" and d[s + 6] in (0, 1) and s + 6 < end:
                found.append([(s, 1), (s + 6, 1)])
    if len(found) != 1:
        raise ViewPropsError("view %r has no display style of its own that we can read (%d found)"
                             % (view_name, len(found)))
    return found[0]


def _offsets(r, d, view_name, part):
    if part.get("anchor") == "style":          # fields counted from the view's display style byte
        if not part["fields"]:
            raise ViewPropsError("not measured yet")
        s = style_offsets(r, d, view_name)[0][0]
        return [(s + rel, size) for rel, size in part["fields"]]
    if not part["fields"]:
        raise ViewPropsError("not measured yet")
    if part["fields"] == [["moUnitComponent_c", 1, 558, 1], ["moUnitComponent_c", 1, 564, 1]]:
        return style_offsets(r, d, view_name)
    return field_offsets(r, d, view_name, part["fields"])


def set_fields(d, view_name, part, value_of):
    """New Definition with ``part``'s fields set to the values of ``value_of`` (a key of part["values"])."""
    if value_of not in part["values"]:
        raise ViewPropsError("%r is not measured (have %s)" % (value_of, ", ".join(sorted(part["values"]))))
    if not part.get("fields"):
        raise ViewPropsError("not measured yet")
    r = renumber.walk(d)
    out = bytearray(d)
    for (off, size), k in zip(_offsets(r, d, view_name, part), range(len(part["fields"]))):
        now = bytes(d[off:off + size]).hex()
        known = {vals[k] for vals in part["values"].values()}
        if now not in known:
            raise ViewPropsError("view %r is in a display state nobody measured (field %d = %s)" % (view_name, k, now))
        out[off:off + size] = bytes.fromhex(part["values"][value_of][k])
    out = bytes(out)
    renumber.walk(out)
    return out


def set_view_props(raw, view_name, display=None, tangent=None, table=None, force=False):
    """Bytes of ``raw`` with ``view_name``'s display style and/or tangent-edge display changed."""
    if not (ENABLED or force):
        raise ViewPropsError("writing view display properties natively is not enabled yet")
    if display is not None and display not in DISPLAY_STYLES:
        raise ViewPropsError("display style is one of %s" % ", ".join(DISPLAY_STYLES))
    if tangent is not None and tangent not in TANGENT_MODES:
        raise ViewPropsError("tangent edges are one of %s" % ", ".join(TANGENT_MODES))
    t = table or load_table()
    arch = container.parse(raw)
    d = arch.get(DEFINITION)
    if display is not None:
        d = set_fields(d, view_name, t["display"], display)
    if tangent is not None:
        if not (TANGENT or force):
            raise ViewPropsError("writing tangent edges natively is not enabled yet")
        d = set_fields(d, view_name, t["tangent"], tangent)
    return caches.added_view_payload(raw, {DEFINITION: d})


# ---- FreeCAD side (fcbridge calls this; no FreeCAD import) ----

# FreeWorks's Display Style names (drawings.DISPLAY_STYLES, the view property SWDisplayStyle) -> table keys
STYLE_KEYS = {"Wireframe": "wireframe", "Hidden Lines Visible": "hlv", "Hidden Lines Removed": "hlr",
              "Shaded": "shaded", "Shaded With Edges": "shaded_edges"}
STYLE_NAMES = {v: k for k, v in STYLE_KEYS.items()}


def read_style(d, r, view_name, table=None):
    """The display style stored for ``view_name`` (a table key), or None when its bytes match no measured style."""
    part = (table or load_table())["display"]
    try:
        offs = _offsets(r, d, view_name, part)
    except ViewPropsError:
        return None
    now = [bytes(d[o:o + n]).hex() for o, n in offs]
    hit = [k for k, vals in part["values"].items() if k != "base" and vals == now]
    return hit[0] if len(hit) == 1 else None


def read_tangent(d, r, view_name, table=None):
    """The tangent-edge mode stored for ``view_name`` ("visible", "hidden", "fonted"), or None when the table
    has no tangent fields yet or the bytes match no measured mode."""
    part = (table or load_table()).get("tangent") or {}
    if not part.get("fields"):
        return None
    try:
        offs = _offsets(r, d, view_name, part)
    except ViewPropsError:
        return None
    now = [bytes(d[o:o + n]).hex() for o, n in offs]
    hit = [k for k, vals in part["values"].items() if k in TANGENT_MODES and vals == now]
    return hit[0] if len(hit) == 1 else None


def tangent_measured(table=None):
    """The tangent modes the table can write (empty until drwprops-w03 is learned)."""
    try:
        part = (table or load_table()).get("tangent") or {}
    except ViewPropsError:
        return set()
    return set(part.get("values", {})) & set(TANGENT_MODES) if part.get("fields") else set()


def read_tangents(raw, names, table=None):
    """{view name: tangent mode or None}."""
    t = table or load_table()
    d = container.parse(raw).get(DEFINITION)
    r = renumber.walk(d)
    return {n: read_tangent(d, r, n, t) for n in names}


def read_styles(raw, names, table=None):
    """{view name: style key or None} for the named views of a drawing's bytes."""
    t = table or load_table()
    d = container.parse(raw).get(DEFINITION)
    r = renumber.walk(d)
    return {n: read_style(d, r, n, t) for n in names}


def props_spec(obj):
    """{"display": key, "tangent": mode} that a TechDraw view asks for. FreeWorks keeps SOLIDWORKS's Display
    Style in the view's SWDisplayStyle (drawings.set_display_style); a stock view has only HardHidden (hidden
    lines shown: HLV, else HLR). Tangent edges: SmoothVisible (visible / hidden)."""
    style = STYLE_KEYS.get(getattr(obj, "SWDisplayStyle", "") or "")
    hidden = bool(getattr(obj, "HardHidden", False))
    if style is None or (style in ("hlr", "hlv") and hidden != (style == "hlv")):
        style = "hlv" if hidden else "hlr"      # hidden lines switched on the view itself: that wins
    return {"display": style, "tangent": "visible" if getattr(obj, "SmoothVisible", True) else "hidden"}


# ---- learning a field table from SOLIDWORKS's own one-edit saves ----

def _span_objects(r, d, view_name):
    """{(class, n inside the view span): (body start, object end)}."""
    lo, hi = view_span(r, d, view_name)
    objs = sorted(r.objects.values(), key=lambda co: co[1])
    out, seen = {}, {}
    for k, (c, o) in enumerate(objs):
        if not lo <= o < hi:
            continue
        end = objs[k + 1][1] if k + 1 < len(objs) else len(d)
        body = o + (6 + struct.unpack_from("<H", d, o + 4)[0] if d[o:o + 2] == b"\xff\xff" else 2)
        n = seen.get(c, 0)
        seen[c] = n + 1
        out[(c, n)] = (body, min(end, hi))
    return out


def learn_fields(samples, view_name):
    """A {"fields", "values"} part of the table from SOLIDWORKS's saves. ``samples``: one dict per part,
    {"base": Definition of the no-edit re-save, key: Definition of the save with that one edit, ...}; every part
    has the same keys. A field is a byte of an object inside ``view_name``'s span that differs from the re-save in
    every part for some key, and whose value for each key (and for "base") is the same on every part; bytes that
    differ but not alike on every part are save noise and left out. A changed object length (an insert) cannot
    be learned this way (ViewPropsError)."""
    keys = sorted(k for k in samples[0] if k != "base")
    per_part = []
    for s in samples:
        b = s["base"]
        rb = renumber.walk(b)
        ob = _span_objects(rb, b, view_name)
        vals = {}
        for key in keys:
            w = s[key]
            rw = renumber.walk(w)
            ow = _span_objects(rw, w, view_name)
            if set(ow) != set(ob):
                raise ViewPropsError("%s: the view's objects change (%s)" % (key, sorted(set(ow) ^ set(ob))[:3]))
            for ck, (s0, e0) in ob.items():
                s1, e1 = ow[ck]
                if e1 - s1 != e0 - s0:
                    raise ViewPropsError("%s: %s #%d changes length (%d -> %d)" % (key, ck[0], ck[1], e0 - s0, e1 - s1))
                for rel in range(e0 - s0):
                    if b[s0 + rel] != w[s1 + rel]:
                        vals.setdefault((ck, rel), {})
            for (ck, rel), v in vals.items():
                v["base"] = b[ob[ck][0] + rel]
                v[key] = w[ow[ck][0] + rel]
        for (ck, rel), v in vals.items():          # fill keys where that byte did not change
            for key in keys:
                if key not in v:
                    w = s[key]
                    v[key] = w[_span_objects(renumber.walk(w), w, view_name)[ck][0] + rel]
        per_part.append(vals)
    common = set(per_part[0])
    for p in per_part[1:]:
        common &= set(p)
    fields = sorted(pos for pos in common if all(p[pos] == per_part[0][pos] for p in per_part))
    if not fields:
        raise ViewPropsError("no byte changes alike on every part")
    return {"fields": [[ck[0], ck[1], rel, 1] for ck, rel in fields],
            "values": {k: ["%02x" % per_part[0][pos][k] for pos in fields] for k in ["base"] + keys}}


def anchor_to_style(part, samples, view_name):
    """The learned ``part`` with its fields counted from the display style byte (style_offsets) when every field
    sits at the same distance from it on every part's re-save, else ``part`` unchanged. The display style record
    moves between drawings; a field next to it moves with it."""
    rels = None
    for s in samples:
        d = s["base"]
        r = renumber.walk(d)
        try:
            st = style_offsets(r, d, view_name)[0][0]
        except ViewPropsError:
            return part
        spans = _span_objects(r, d, view_name)
        mine = [spans[(c, n)][0] + rel - st for c, n, rel, _size in part["fields"]]
        if any(abs(x) > 256 for x in mine) or (rels is not None and mine != rels):
            return part
        rels = mine
    return {"anchor": "style", "fields": [[x, 1] for x in rels], "values": part["values"]}
