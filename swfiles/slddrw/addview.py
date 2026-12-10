# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add a drawing view to a native drawing (.slddrw) without SOLIDWORKS.

The new view's objects are spliced into the Definition object archive (mfc.insert renumbers every
reference after them), its six log entries into Definition's header and Header2, and the search index
(KeyWords) and document properties get the new view. The display caches are dropped; SOLIDWORKS rebuilds
them from the model on open (caches.py, PC tests drwcache-01 to 01d).

Measured on SOLIDWORKS 2024 saves (drw-witness-01 W07, W08, W09 from W00; R07 from R00): the rebuilt
Definition and Header2 have SOLIDWORKS's length and walk end to end; they differ only in time stamps,
save counters and layout doubles that SOLIDWORKS recomputes from the model.
"""

import re
import struct

from ..sldasm import container
from . import caches, viewblocks
from .mfc import insert, renumber

DEFINITION = "Contents/Definition"
HEADER2 = "Header2"
VIEW_CLASSES = ("moAbsoluteView", "moUnfoldedView")


GATE_OFF = False
ALLOW_DIMENSIONED = False   # set by tests that compare against SOLIDWORKS
MEASURED_VIEW_CLASSES = ("moAbsoluteView", "moUnfoldedView")
PART_ENTRIES = "none"   # "none": empty list, as SOLIDWORKS's own resave (drw-e2e-02e: opens 0/0); "template": W07-W09 entries


class AddViewError(Exception):
    pass


def _notes(r):
    out = {}
    for key, off, _owner in r.notes:
        out.setdefault(key, []).append(off)
    return out


def _cstring_at(data, start, end):
    m = re.compile(rb"\xff\xfe\xff(.)", re.S).search(data, start, end)
    if not m:
        return None
    n = m.group(1)[0]
    return data[m.end():m.end() + 2 * n].decode("utf-16le", "replace")


def _handle_text(r, data, oi):
    name, at = r.objects[oi]
    return _cstring_at(data, at, r.ends.get(oi, at + 600))


def views(r, data):
    """[(object index, view name, class)] of the drawing views in archive order."""
    out = []
    for at, name, oi in r.trace:
        if name in VIEW_CLASSES:
            out.append((oi, _cstring_at(data, at, r.ends[oi]), name))
    return out


def next_instance(data, part_title):
    """'<part>-N' with N one past the highest instance number of that part in the drawing."""
    text = data.decode("latin-1")
    # each character escaped on its own (escaping the whole title put a NUL after the backslash of an escaped
    # '-', so a title with a hyphen never matched and the new view got instance 1)
    pat = re.compile("".join(re.escape(c) + "\x00" for c in part_title) + r"-\x00((?:\d\x00)+)", re.I)
    nums = [int(m.group(1).replace("\x00", "")) for m in pat.finditer(text)]
    return "%s-%d" % (part_title, max(nums, default=0) + 1)


def _host_symbols(r, data, part_title, parent):
    host = {}
    part = [e for e in getattr(r, "ext", ()) if e[1] == 2 and
            (_handle_text(r, data, e[3]) or "").lower() == part_title.lower()]
    doc = [e for e in getattr(r, "ext", ()) if e[1] == 4]
    if not part:
        raise AddViewError("part %r is not referenced by this drawing" % part_title)
    if len(doc) != 1:
        raise AddViewError("expected one drawing reference, found %d" % len(doc))
    host["obj:ext_part"], _k, host["obj:part_path_handle"], host["obj:part_title_handle"] = part[0]
    _o, _k, host["obj:doc_path_handle"], host["obj:doc_title_handle"] = doc[0]
    if parent is not None:
        host["obj:parent_view"] = parent
    return host


def title_count_at(r, data, title_handle):
    """(offset, value) of the u32 view count in the part's title handle: SOLIDWORKS counts the part's views there,
    in the Definition and in Header2's copy (drawing-multiple-view 01 -> 02: 1 -> 2; drw-witness-05 W00 -> W12: 4 -> 5)."""
    from . import delview
    try:
        tc = delview._title_count(r, data, title_handle)
    except (delview.DeleteViewError, AttributeError, struct.error) as e:
        raise AddViewError("the part's view count is not the measured layout (%s)" % e)
    return tc, struct.unpack_from("<I", data, tc)[0]


def header2_title_count_edits(r, header2, title, views_before, delta=1):
    """Edits of Header2's copy of the part's title handle (the one holding views_before) by delta."""
    hits = []
    for oi, (c, _o) in r.objects.items():
        if c == "moCStringHandle_c" and _handle_text(r, header2, oi) == title:
            try:
                tc, n = title_count_at(r, header2, oi)
            except AddViewError:
                continue
            if n == views_before:
                hits.append(tc)
    if len(hits) > 1:
        raise AddViewError("Header2 holds more than one view count for %s" % title)
    return [_u32_set(tc, views_before + delta) for tc in hits]


def _u16_add(data, off, n):
    return (off, 2, struct.pack("<H", struct.unpack_from("<H", data, off)[0] + n))


def _u32_set(off, v):
    return (off, 4, struct.pack("<I", v))


def host_margin(r, data, vs):
    """The gap between a view's outline and its geometry box in this drawing (4.2 mm on the witness-01
    cylinder drawing, 5.94 mm on the ladder drawings; the same for every view of a drawing)."""
    for oi, _n, _c in vs:
        b = data[r.objects[oi][1]:r.ends[oi]]
        for o in range(0, len(b) - 104):
            v = struct.unpack_from("<13d", b, o)
            if (v[12] == 1.0 and v[10] == 0.0 and 0.01 <= v[11] <= 100 and all(-10 < x < 10 for x in v[:8])
                    and v[0] < v[4] < v[6] < v[2] and v[1] < v[5] < v[7] < v[3]):
                return round(v[4] - v[0], 9)
    return 0.0042


_STAMP_NODE = re.compile(rb"\x03\x00\x00\x00(.{4})\xff\xfe\xff(.)", re.S)


def host_part_stamp(r, data):
    """The part stamp (viewblocks.MODEL_PART_STAMP) that the host's own model views hold, or None.

    Read from each moNodeName_c right after a moReferenceInternal_c whose layout is the measured model-view
    one (u32 3, stamp flag, configuration CString; zeros before the save time; u32 0x65 before the count).
    None when there is no such view or the views disagree; the template's values are kept then."""
    objs = sorted((o, c) for c, o in r.objects.values())
    found = set()
    for k in range(1, len(objs) - 1):
        if objs[k][1] != "moNodeName_c" or objs[k - 1][1] != "moReferenceInternal_c":
            continue
        start, end = objs[k][0], objs[k + 1][0]
        if end - start < 400:
            continue
        flag_at = end - 381
        m = _STAMP_NODE.match(data, flag_at - 4)
        if not m or data[end - 307:end - 299] != b"\0" * 8 or struct.unpack_from("<I", data, end - 265)[0] != 0x65:
            continue
        time_ = struct.unpack_from("<I", data, end - 299)[0]
        if time_ in (0, 0xFFFFFFFF):
            continue
        found.add((struct.unpack_from("<I", data, flag_at)[0], time_, struct.unpack_from("<I", data, end - 261)[0]))
    if len(found) != 1:
        return None
    flag, time_, count = found.pop()
    return {"flag": flag, "time": time_, "count": count}


def definition_add_view(definition, view_name, part_title, centre, scale, geom_box, origin, kwords,
                        orientation=None, parent_name=None, configuration="Default", when=None, stamp=None,
                        model_box=None, direction=(0, -1, 0), side="below", use_sheet_scale=False):
    """(new Definition, ids, instance, serial). orientation: '*Right'/'*Isometric' for a model view;
    parent_name: the view a projected view is projected from (orientation None)."""
    try:
        r = renumber.walk(definition)
    except Exception as e:
        raise AddViewError("drawing layout not supported yet (%s)" % e)
    from .addnote import unchecked_layout
    why = unchecked_layout(r)
    if why:
        raise AddViewError("views are not added yet on drawings with %s" % why)
    # The walk now reads dimensions, but added views on dimensioned drawings are not yet checked by
    # SOLIDWORKS reopening our saves (MkPin-L05 W07 matched up to the model entity list only).
    dims = sorted({c for c, _ in r.objects.values() if c.startswith("moDisplay") and c.endswith("Dim_c")})
    if dims and not ALLOW_DIMENSIONED:
        raise AddViewError("adding views to drawings with dimensions is not supported yet")
    # Only drawings whose views are model and projected views are measured (detail, section, auxiliary... are not).
    other = sorted({c for c, _ in r.objects.values() if c.endswith("View") and c not in MEASURED_VIEW_CLASSES})
    if other:
        raise AddViewError("adding views to drawings with detail, section or other derived views is not supported yet")
    notes = _notes(r)
    if len(notes.get("sheet_count", ())) != 1:
        raise AddViewError("only single-sheet drawings are measured")
    nf = notes["next_feature_id"][0]
    reference_id = struct.unpack_from("<I", definition, nf + 4)[0]
    ids = caches.keywords_view_ids(kwords, reference_id)
    serial = max(viewblocks.view_serials(definition), default=0) + 1
    instance = next_instance(definition, part_title)
    vs = views(r, definition)
    if not vs:
        raise AddViewError("drawing has no view to place the new view after")
    parent = None
    if orientation is None:
        match = [oi for oi, name, _c in vs if name == parent_name]
        if not match:
            raise AddViewError("parent view %r not found" % parent_name)
        parent = match[0]
    host = _host_symbols(r, definition, part_title, parent)
    tc, n_views = title_count_at(r, definition, host["obj:part_title_handle"])
    if not 1 <= n_views <= len(vs):
        raise AddViewError("the part's view count is not the measured layout")
    if any(name == view_name for _oi, name, _c in vs):
        raise AddViewError("a view named %r exists" % view_name)

    if orientation is not None and model_box is None and not GATE_OFF:
        # drw-witness-04: a model view object holds the part's own extents (the template's are the test
        # cylinder's); without the part's box SOLIDWORKS reports the drawing as needing repair
        raise AddViewError("an added %s model view needs the part's size to be stored natively"
                           % orientation.strip("*"))
    margin = host_margin(r, definition, vs)
    log, log_sites = viewblocks.log_block(view_name, ids, stamp=stamp)
    if orientation is None:
        try:
            view, view_sites = viewblocks.projected_view_block(view_name, instance, ids, serial, centre, scale,
                                                               geom_box, origin, configuration, when, margin,
                                                               model_box, direction, side)
        except ValueError as e:
            raise AddViewError(str(e))
    else:
        view, view_sites = viewblocks.model_view_block(view_name, instance, ids, serial, centre, scale,
                                                       geom_box, origin, orientation, configuration, when, margin,
                                                       model_box, host_part_stamp(r, definition),
                                                       use_sheet_scale)
    inserts = [dict(offset=nf, block=log, sites=log_sites, host=host),
               dict(offset=max(r.ends[oi] for oi, _n, _c in vs), block=view, sites=view_sites, host=host)]
    me = notes["model_entries"][0]
    n_entries = struct.unpack_from("<I", definition, me)[0]
    extra = []
    # SOLIDWORKS keeps a model entity list for views added in the session and drops it on the next save
    # (drw-witness-03: BASE 15 entries, plain resave 0). A new view next to a stale list makes it ask for a
    # repair (drw-e2e-02d). The list is emptied, or replaced by the measured template's two entries.
    if PART_ENTRIES == "keep":
        pass
    elif n_entries or PART_ENTRIES == "template":
        owner = [oi for at, name, oi in r.trace if name == "moReferenceModel_c" and at < me][-1]
        span = r.ends[owner] - 16 - me if n_entries else 0
        if PART_ENTRIES == "template":
            part, part_sites = viewblocks.part_reference_block(part_title, configuration)
            block = part + b"\0\0\0\0" if n_entries else part
            inserts.append(dict(offset=me, replace=span, block=block, sites=part_sites, host=host))
        else:
            inserts.append(dict(offset=me, replace=span, block=b"\0\0\0\0", sites=[], host={}))
    edits = extra + [_u16_add(definition, notes["list_count"][0], 6),
             _u32_set(nf + 4, reference_id + 7),
             _u16_add(definition, notes["sheet_count"][0], 1),
             _u32_set(notes["after_named_views"][0] + 13, serial + 1),
             _u32_set(tc, n_views + 1)]
    out = insert.rebuild(definition, r, inserts, edits, SCHEMAS)
    renumber.walk(out)          # the result must walk end to end
    return out, ids, instance, serial


# class schemas SOLIDWORKS 2024 declares for classes a host may not have yet (W07 inline declarations)
SCHEMAS = {"moUnfoldedView": 1, "moDVAlign_c": 1, "moEdgeRef_c": 1, "moEndFaceSurfIdRep_c": 1, "moFR_c": 1,
           "moExtObject_c": 1, "moFromSktEntSurfIdRep_c": 1}


def part_view_count(definition, part_title):
    """(the part's title as stored, its view count) in a Definition."""
    r = renumber.walk(definition)
    host = _host_symbols(r, definition, part_title, None)
    return _handle_text(r, definition, host["obj:part_title_handle"]), title_count_at(r, definition,
                                                                                     host["obj:part_title_handle"])[1]


def header2_add_view(header2, view_name, ids, stamp=None, title=None, views_before=None):
    r = renumber.walk_header2(header2)
    notes = _notes(r)
    nf = notes["next_feature_id"][0]
    log, sites = viewblocks.log_block(view_name, ids, stamp=stamp)
    edits = [_u16_add(header2, notes["list_count"][0], 6),
             _u32_set(nf + 4, struct.unpack_from("<I", header2, nf + 4)[0] + 7)]
    if title is not None:
        edits += header2_title_count_edits(r, header2, title, views_before)
    out = insert.rebuild(header2, r, [dict(offset=nf, block=log, sites=sites, host={})], edits)
    renumber.walk_header2(out)
    return out


def add_view(raw, view_name, part_title, centre, scale, geom_box, origin, orientation=None, parent_name=None,
             configuration="Default", sheet=None, model_file=None, model_path=None, when=None, stamp=None,
             model_box=None, direction=(0, -1, 0), side="below", use_sheet_scale=False):
    """Bytes of the .slddrw ``raw`` with one added view.

    use_sheet_scale: the model view follows the sheet scale (SOLIDWORKS "Use sheet scale"); off by default,
    as SOLIDWORKS stores a view given its own scale (drw-e2e-02f-r3). Projected views keep their template.

    centre (x, y), geom_box (xmin, ymin, xmax, ymax), origin (x, y): sheet metres; scale: number (2 for 2:1).
    A model view needs orientation ('*Right' or '*Isometric', the measured ones) and model_box ((min xyz),
    (max xyz) of the part in its own axes, metres; the stored view origin is computed from it); a projected
    view needs parent_name, its direction (reader convention: (0, -1, 0), (0, 1, 0), (1, 0, 0) or (-1, 0, 0))
    and the side of the parent it sits on ('below' or 'right'; see viewblocks.PROJ_SIDES). sheet: sheet name (default: the only sheet). model_file / model_path: the part's file name
    and full path for the search index and document properties (default from part_title).
    """
    arch = container.parse(raw)
    kw = arch.get(caches.KEYWORDS)
    title, views_before = part_view_count(arch.get(DEFINITION), part_title)
    definition, ids, instance, serial = definition_add_view(
        arch.get(DEFINITION), view_name, part_title, centre, scale, geom_box, origin, kw,
        orientation, parent_name, configuration, when, stamp, model_box, direction, side, use_sheet_scale)
    repl = {DEFINITION: definition, HEADER2: header2_add_view(arch.get(HEADER2), view_name, ids, stamp,
                                                                         title, views_before)}
    if sheet is None:
        sheets = re.findall(r'<Sheet id="[^"]*" Name="([^"]*)"', kw[1:].decode("utf-8"))
        if len(sheets) != 1:
            raise AddViewError("name the sheet (found %d)" % len(sheets))
        sheet = sheets[0]
    if model_file is None:
        files = [f for f in re.findall(r'<View [^>]*>([^<]*)</View>', kw[1:].decode("utf-8"))
                 if f.lower().startswith(part_title.lower() + ".")]
        if not files:   # save-safety D7: a guessed file name may not be found by SOLIDWORKS
            raise AddViewError("no view of %s in this drawing names its part file" % part_title)
        model_file = files[0]
    repl[caches.KEYWORDS] = caches.keywords_add_view(kw, sheet, view_name, model_file, configuration,
                                                     instance, part_title, ids)
    info = arch.get(caches.INFO)
    if info is not None and model_path is None:
        rows = [row for row in caches.info_views(info)
                if re.split(r"[\\/]", row[2])[-1].lower().startswith(part_title.lower() + ".")]
        model_path = rows[0][2] if rows else None
    if info is not None and model_path:
        repl[caches.INFO] = caches.info_add_view(info, configuration, model_path, view_name, sheet)
    return caches.added_view_payload(raw, repl)
