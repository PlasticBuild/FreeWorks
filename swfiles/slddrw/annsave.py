# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As side of the drawing annotations read by annotations.py: what a FreeCAD edit to them means for the
.SLDDRW file. The rule is "saved natively, or refused in plain words": nothing is dropped silently.

Saved natively today (by writer.py, checked against SOLIDWORKS's own saves in tests/test_slddrw_annsave.py):
- center marks follow their view when the view is moved or rescaled. SOLIDWORKS keeps each mark's stored
  sheet point as view centre + (point - view centre) x new/old scale; the writer's view move and scale plans
  already rewrite those points exactly (5 scale witnesses and 5 move saves, all to 3e-17 m).
- a detail or section view's label letter changed, and a view renamed (labeledit.py, from SOLIDWORKS's own
  one-edit saves: label_edits() finds them, apply_label_edits() writes them after the writer).
- a whole center mark deleted (cmarkedit.py: the mark's objects leave the Definition archive and every later
  reference is renumbered, as SOLIDWORKS's own delete does), when the walker reads the whole drawing; any other
  drawing refuses with the reason.
Refused for now, with the reason (the SOLIDWORKS record edits are not measured yet):
- a center mark moved, deleted only in part (one arm) or added; other cosmetic lines, center lines or cosmetic
  points added; a center line opened from the file (centerlines.py) deleted;
- a view that carries a symbol moved or rescaled (SOLIDWORKS moves them with the view), a table edited, a datum
  tag or balloon moved, GD&T and datum texts changed to another length.
Symbol deletes and moves and same-length symbol text edits are written by symedit.py (checked against SOLIDWORKS's
own saves, annladder050-r5).
"""
import json

TOL = 1e-6  # view units (mm), for cosmetic edge end points
NEAR = 0.02     # mm on the sheet: opened from a FreeCAD file again, center marks are put on their circles anew, and TechDraw
#                 finds the middle of a view, which everything in it is measured from, only to about 0.006 mm


def _edges(view):
    """Cosmetic edges of a view as ((x1, y1), (x2, y2)), of a circle or an arc the ends of its level diameter. Matched by
    geometry, not by tag: TechDraw gives cosmetic edges new tags when the FreeCAD document is saved and reopened."""
    try:
        edges, out, drawn = list(view.CosmeticEdges), [], None
        for e in edges:
            try:
                radius = e.Radius
            except Exception:       # a line has none
                out.append(((e.Start.x, e.Start.y), (e.End.x, e.End.y)))
                continue
            if drawn is None:
                from swstyle import cosmeticsafe
                drawn = cosmeticsafe.names(view)
            c, name = e.Center, drawn.get(e.Tag, "")
            if name.startswith("Edge"):         # after reopening, Center has y the other way round, though it is drawn right
                c = cosmeticsafe.flat(view, view.getEdgeByIndex(int(name[4:])).Curve.Center)
            out.append(((c.x - radius, c.y), (c.x + radius, c.y)))
        return out
    except Exception:
        return []


def _same(edge, ends, tol=TOL):
    a, b = edge
    p, q = [tuple(e) for e in ends]
    near = lambda u, v: abs(u[0] - v[0]) <= tol and abs(u[1] - v[1]) <= tol  # noqa: E731
    if p == q:      # a circle in a FreeCAD file from before 0.5.5: only its middle was noted
        a = b = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    return (near(a, p) and near(b, q)) or (near(a, q) and near(b, p))


def _length(edge):
    a, b = edge
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** .5


def _key(line):
    """What identifies a center line across a FreeCAD save and reopen: TechDraw gives center lines new tags
    when the document is reopened (seen on the PC, fc_slddrw_centerlines), but keeps the two edges it runs
    between. None when the line has no edge list."""
    e = getattr(line, "Edges", None)
    return tuple(sorted(e)) if e else None


def _center_line_changes(view, name, shown, native=None):
    """Center lines opened from the file (shown: their edge pairs) against the view's center lines now.
    native: a list that takes the names of deleted center lines instead of a refusal sentence when
    centerlines.delete_on() (written by centerlines.delete, or refused with its reason)."""
    from . import centerlines
    if not centerlines.delete_on():
        native = None
    now = [_key(c) for c in list(getattr(view, "CenterLines", []) or [])]
    want = [tuple(c["edges_shown"]) if c.get("edges_shown") else None for c in shown]
    out = []
    if None in now or None in want:      # nothing to match by: count only
        if len(now) > len(shown):
            out.append("center lines were added to %s" % name)
        elif len(now) < len(shown):
            out.append("a center line was deleted from %s (deleting center lines is not saved yet)" % name)
        return out
    left = list(now)
    for c, k in zip(shown, want):
        if k in left:
            left.remove(k)
        elif native is not None:
            native.append(c["name"])
        else:
            out.append("center line %s was deleted from %s (deleting center lines is not saved yet)"
                       % (c["name"], name))
    if left:
        out.append("center lines were added to %s" % name)
    return out


def center_mark_deletes(doc, layout):
    """Names of the center marks deleted whole in FreeCAD (every arm gone, none moved): cmarkedit.delete()."""
    deleted = []
    refusals(doc, layout, deleted)
    return deleted


NATIVE_DELETE = ("surface_finish", "datum", "gtol", "balloon")   # symedit.py, checked against SOLIDWORKS (r5)
NATIVE_MOVE = ("surface_finish", "gtol", "datum", "balloon")   # symedit.py, ann-witness-02 W07/W09/W11/W13
NATIVE_TEXT = ("surface_finish", "datum", "gtol")   # finish texts any length (r8), the others same length (r5)
MOVE_WHY = {}   # (datum and balloon moves are written since symmove050)


def _carry_on():
    from . import symedit
    return symedit.carry_on()


def carry_list(layout, edits):
    """symedit.carry's input: {name: (dx, dy)} in sheet metres."""
    return {name: (dx, dy) for name, (dx, dy) in (edits.get("carry") or {}).items()}


def _points(view):
    """Cosmetic points of a view as (x, y)."""
    try:
        return [(p.Point.x, p.Point.y) for p in view.CosmeticVertexes]
    except Exception:
        return []


def record(doc, layout):
    """The lines and points the drawing's own sketches and dimensions gave a view as it opened: v["lines_shown"] (without
    the center marks', which are layout["center_marks"]) and v["points_shown"]. They are no edits on Save As."""
    marks = {}
    for cm in layout.get("center_marks", []):
        marks.setdefault(cm.get("object"), []).extend(cm.get("ends") or [])
    for v in layout.get("views", []):
        view = doc.getObject(v.get("object") or "")
        if view is None:
            continue
        lines = [e for e in _edges(view) if not any(_same(e, arm) for arm in marks.get(view.Name, []))]
        points = _points(view)
        if lines:
            v["lines_shown"] = lines
        if points:
            v["points_shown"] = points


def refusals(doc, layout, native_deletes=None, native_symbols=None, note_edits=None):
    """Plain sentences for every annotation change Save As cannot write yet (empty list = nothing refused).
    native_deletes: a list that takes the names of whole deleted center marks (and, with centerlines.delete_on(),
    deleted center lines; with revdelete.delete_on(), deleted revision tables) instead of a refusal sentence (the
    caller writes them with apply_center_mark_deletes,
    or refuses with its reason).
    native_symbols: {"deletes": [], "moves": {}} that takes the symbol deletes and moves symedit.py writes
    (name -> ((old x, y), (new x, y)) sheet metres) instead of refusal sentences.
    note_edits: {note text: {"leader_off": True}} that takes a note leader deleted in FreeCAD instead of a refusal
    sentence, when notefmt.ENABLED (drw-noteleader-02 N01: SOLIDWORKS turns the leader off and keeps its points)."""
    out = []
    views = {v["name"]: doc.getObject(v.get("object") or "") for v in layout.get("views", [])}
    marks = {}
    for cm in layout.get("center_marks", []):
        view = doc.getObject(cm.get("object") or "")
        if view is not None and cm.get("ends"):
            marks.setdefault(view.Name, []).append(cm)
    opened = {v["name"]: v for v in layout.get("views", [])}
    for name, view in views.items():
        if view is None:
            continue
        left = _edges(view)
        tol = NEAR / (float(getattr(view, "Scale", 1) or 1))
        broken = []
        gone = 0
        for line in opened[name].get("lines_shown") or ():
            i = next((k for k, e in enumerate(left) if _same(e, line, tol)), None)
            if i is None:
                gone += 1
            else:
                left.pop(i)
        if gone:
            out.append("%d line(s) drawn in %s were moved or deleted (not saved yet)" % (gone, name))
        for cm in marks.get(view.Name, []):
            hits = []
            for arm in cm["ends"]:
                i = next((k for k, e in enumerate(left) if _same(e, arm, tol)), None)
                if i is not None:
                    hits.append(left.pop(i))
            if len(hits) < len(cm["ends"]):
                broken.append((cm, len(hits)))
        for cm, kept in broken:
            arm = _length(tuple(tuple(p) for p in cm["ends"][0]))
            # an unmatched line of the mark's own arm length in the same view: the cross was moved or edited
            i = next((k for k, e in enumerate(left) if abs(_length(e) - arm) <= TOL), None)
            if i is not None:
                left.pop(i)
                out.append("center mark %s in %s was moved (SOLIDWORKS keeps it on its hole)" % (cm["name"], name))
            elif kept:
                out.append("center mark %s in %s was deleted only in part (delete the whole mark, or undo)"
                           % (cm["name"], name))
            elif native_deletes is not None:
                native_deletes.append(cm["name"])
            else:
                out.append("center mark %s in %s was deleted" % (cm["name"], name))
        if left:
            out.append("%d cosmetic line(s) or center mark(s) were added to %s" % (len(left), name))
        out += _center_line_changes(view, name, [c for c in layout.get("center_lines", [])
                                                  if c.get("object") == view.Name and (c.get("tag") or c.get("edges_shown"))],
                                    native_deletes)
        points = opened[name].get("points_shown") or ()
        if any(not any(abs(x - p[0]) <= tol and abs(y - p[1]) <= tol for p in points) for x, y in _points(view)):
            out.append("cosmetic points were added to %s" % name)
    for a in layout.get("symbols", []) + layout.get("tables", []):
        if not a.get("object"):
            continue
        what = {"surface_finish": "surface finish symbol", "datum": "datum tag", "gtol": "geometric tolerance",
                "balloon": "balloon", "bom": "BOM table", "revision": "revision table"}.get(a["kind"], "table")
        obj = doc.getObject(a["object"])
        if a.get("leader") and doc.getObject(a["leader"]) is None and obj is not None:
            out.append("the leader of %s %s was deleted (not saved yet)" % (what, a["name"]))
        if obj is None:
            if native_symbols is not None and a["kind"] in NATIVE_DELETE:
                native_symbols["deletes"].append(a["name"])
            elif a["kind"] == "revision" and native_deletes is not None and _revdelete_on():
                native_deletes.append(a["name"])   # revdelete.delete (apply_center_mark_deletes)
            else:
                out.append("%s %s was deleted" % (what, a["name"]))
            continue
        sheet = doc.getObject(a.get("spreadsheet") or "") if a.get("spreadsheet") else None
        if sheet is not None and a.get("cell_texts"):
            def text(addr):
                try:
                    v = sheet.get(addr)
                except Exception:          # an empty cell
                    return ""
                return v if isinstance(v, str) else str(v)
            changed = sorted(addr for addr, t in a["cell_texts"].items() if text(addr) != t)
            from . import celledit
            from . import revrowadd
            if a["kind"] == "revision" and revrowadd.add_on():
                # texts typed in the row just below a revision table: a new revision row (revrowadd.py, its switch)
                changed += [addr for addr in _row_below(a["cell_texts"]) if text(addr)]
            beside = sorted(set(sheet.getNonEmptyCells()) - set(a["cell_texts"]) - set(changed))
            if beside:
                out.append("text was typed beside %s %s in cell %s" % (what, a["name"], ", ".join(beside)))
            if changed and native_symbols is not None and celledit.enabled():
                native_symbols.setdefault("cells", []).append(
                    (a["kind"], a["name"], dict(a["cell_texts"]), {addr: text(addr) for addr in changed}))
            elif changed:
                out.append("the text of %s %s was changed in cell %s (editing table texts is not saved yet)"
                           % (what, a["name"], ", ".join(changed)))
        if a["kind"] == "balloon" and getattr(obj, "TypeId", "") == "TechDraw::DrawViewBalloon":
            from . import symedit
            old_text, new_text = a.get("text") or "", getattr(obj, "Text", "")
            if new_text != old_text and symedit.balloon_text_on():
                # a balloon's text (symedit.balloon_texts, its switch; off: saveguard refuses it as before)
                why = symedit.balloon_text_ok(old_text, new_text)
                if native_symbols is not None and not why:
                    native_symbols.setdefault("balloon_texts", {})[a["name"]] = (old_text, new_text)
                else:
                    out.append("the text of balloon %s was changed to %r (%s)"
                               % (a["name"], new_text, why or "not saved yet"))
        edited = symbol_text_changes(obj, a)
        if edited:
            if native_symbols is not None and a["kind"] in NATIVE_TEXT:
                native_symbols.setdefault("texts", {})[a["name"]] = edited
            else:
                out.append("the text of %s %s was changed (not saved yet)" % (what, a["name"]))
        sx, sy = _shift(obj)
        # SOLIDWORKS moves a view's symbols with it: with symedit.CARRY a moved view takes its symbols along
        # (native_symbols["carry"]); a symbol that followed its view in FreeCAD (drawattach) is not a symbol move
        v = next((v for v in layout.get("views", []) if v["name"] == a.get("view")), None)
        view = views.get(a.get("view"))
        moved_view = rescaled = False
        vdx = vdy = 0.0
        if v is not None and view is not None and v.get("position") and v.get("scale"):
            from .fcbridge import _own_xy       # (a view can stand beside its stored point: where it was put, not moved)
            now = _own_xy(view, v)
            vdx, vdy = (now[0] - v["position"][0]) * 1000, (now[1] - v["position"][1]) * 1000
            moved_view = abs(vdx) > 1e-6 or abs(vdy) > 1e-6
            rescaled = abs(view.Scale - v["scale"]) > 1e-12
        carried = _carry_on() and native_symbols is not None and moved_view and not rescaled \
            and a["kind"] in NATIVE_MOVE and a.get("position") and a.get("attach") is not None
        # carried, the symbol is written where SOLIDWORKS puts it (moved with its view, ann-witness-09); one that
        # stays elsewhere on the FreeCAD page is then a symbol move from there. A FreeCAD balloon is drawn in its
        # view (it follows the view by itself), but SOLIDWORKS stores its points on the sheet: they are carried too
        # (drwballoon-w04 W98)
        carry_d = (vdx, vdy) if carried and a["kind"] != "balloon" else (0.0, 0.0)
        # in metres as SOLIDWORKS adds it: the view's new place less its old one (ann-witness-09, to the last bit
        # for most points)
        carry_m = (now[0] - v["position"][0], now[1] - v["position"][1]) if carried else (0.0, 0.0)
        if a.get("xy") and (abs(obj.X.Value - sx - a["xy"][0] - carry_d[0]) > 1e-6
                            or abs(obj.Y.Value - sy - a["xy"][1] - carry_d[1]) > 1e-6):
            if native_symbols is not None and a["kind"] in NATIVE_MOVE and a.get("position") and (
                    a["kind"] != "balloon" or a.get("attach") is not None):
                # a balloon's X, Y are in its view's unscaled coordinates (annshow.make_balloon)
                k = float(getattr(getattr(obj, "SourceView", None), "Scale", 1.0) or 1.0) \
                    if a["kind"] == "balloon" else 1.0
                dx, dy = (obj.X.Value - sx - a["xy"][0] - carry_d[0]) * k / 1000, \
                    (obj.Y.Value - sy - a["xy"][1] - carry_d[1]) * k / 1000
                old = (a["position"][0] + carry_m[0], a["position"][1] + carry_m[1])   # where the carry put it
                native_symbols["moves"][a["name"]] = (old, (old[0] + dx, old[1] + dy))
                if a["kind"] == "balloon":   # its leader end, where the carry put it
                    native_symbols.setdefault("attach", {})[a["name"]] = (a["attach"][0] + carry_m[0],
                                                                          a["attach"][1] + carry_m[1])
            else:
                out.append("%s %s was moved%s" % (what, a["name"], MOVE_WHY.get(a["kind"], "")))
        tip = a.get("origin_xy")
        if a["kind"] == "balloon" and tip and hasattr(obj, "OriginX") and (
                abs(obj.OriginX.Value - tip[0]) > 1e-6 or abs(obj.OriginY.Value - tip[1]) > 1e-6):
            out.append("the arrow of balloon %s was moved off its point (not saved yet; SOLIDWORKS keeps it on the "
                       "model edge)" % a["name"])
        if carried:
            native_symbols.setdefault("carry", {})[a["name"]] = carry_m
        elif moved_view or rescaled:
            out.append("view %s was moved or rescaled and it carries %s %s (moving symbols with their view is "
                       "not saved yet)" % (a["view"], what, a["name"]))
    from . import cutlines
    out += cutlines.refusals(doc, layout)
    for n in layout.get("notes", []):
        gone = [doc.getObject(name) is None for name in [n.get("leader")] + (n.get("leaders_too") or []) if name]
        if any(gone) and doc.getObject(n.get("object") or "") is not None:
            from . import notefmt
            if notefmt.ENABLED and note_edits is not None and n.get("text") and all(gone):
                note_edits.setdefault(n["text"], {})["leader_off"] = True
            else:
                out.append("the leader of note %r was deleted (not saved yet)" % (n.get("text") or "")[:20])
    return out


def label_edits(doc, layout):
    """Label edits Save As writes natively (labeledit.py): {"renames": {old: new}, "letters": [(view, kind, old,
    new)]}. A detail view's letter change also renames the TechDraw view; that is the letter edit, not a rename."""
    views = {v["name"]: doc.getObject(v.get("object") or "") for v in layout.get("views", [])}
    letters, lettered = [], set()
    for v in layout.get("views", []):
        view = views.get(v["name"])
        letter = v.get("letter")
        if view is None or not letter:
            continue
        shown = getattr(view, "Reference", None) if view.TypeId == "TechDraw::DrawViewDetail" else \
            getattr(view, "SectionSymbol", None) if view.TypeId == "TechDraw::DrawViewSection" else None
        if shown is not None and shown != letter:
            letters.append((v["name"], v.get("kind") or ("detail" if view.TypeId == "TechDraw::DrawViewDetail"
                                                          else "section"), letter, shown))
            lettered.add(v["name"])
    renames = {name: view.Label for name, view in views.items()
               if view is not None and view.Label != name and name not in lettered}
    return {"renames": renames, "letters": letters}


def _row_below(cell_texts):
    """The addresses of the row just below a table's cells ({address: text}), one per column."""
    import re
    rc = [re.match(r"^([A-Z]+)(\d+)$", addr) for addr in cell_texts]
    rc = [(m.group(1), int(m.group(2))) for m in rc if m]
    if not rc:
        return []
    below = max(n for _c, n in rc) + 1
    return sorted("%s%d" % (c, below) for c in set(c for c, _n in rc))


def apply_label_edits(raw, edits):
    """The drawing bytes with the label edits written (labeledit.LabelRefused when one cannot be)."""
    from ..sldasm import container
    from . import labeledit
    arch = container.parse(raw)
    names = (labeledit.DEFINITION, labeledit.HEADER, labeledit.VBLISTS, labeledit.KEYWORDS, labeledit.INFO)
    streams = {n: arch.get(n) for n in names if arch.get(n) is not None}
    for view, kind, old, new in edits.get("letters", []):
        streams.update(labeledit.change_letter(streams, old, new, kind))
    for old, new in edits.get("renames", {}).items():
        streams.update(labeledit.rename_view(streams, old, new))
    changed = {n: b for n, b in streams.items() if b != arch.get(n)}
    return container.repack(arch, changed) if changed else raw


def apply_symbol_edits(raw, edits):
    """The drawing bytes with the table cell texts (celledit.py, when its preference is on), symbol text edits,
    deletes and moves written (symedit.SymbolRefused when it cannot be)."""
    from . import symedit
    if not edits:
        return raw
    if edits.get("cells"):
        from . import celledit
        for kind, name, before, after in edits["cells"]:
            try:
                raw = celledit.edit_by_address(raw, kind, before, after)
            except celledit.CellRefused as exc:
                raise symedit.SymbolRefused("table %s: %s" % (name, exc))
    texts = {n: f for n, f in (edits.get("texts") or {}).items() if n not in edits["deletes"]}
    if texts:
        raw = symedit.edit_texts(raw, texts)
    balloons = {n: t for n, t in (edits.get("balloon_texts") or {}).items() if n not in edits["deletes"]}
    if balloons:
        raw = symedit.balloon_texts(raw, balloons)
    if edits["deletes"] or edits["moves"]:
        raw = symedit.edit(raw, edits["deletes"], edits["moves"], edits.get("attach"))
    return raw


TEXT_PROP = "SWSymbolText"      # JSON of a symbol's edited texts, set by the symbol PropertyManager (sympm.py)
SHIFT_PROP = "SWSymbolShift"    # how far (mm) its redrawn picture's centre moved, so it is not taken for a move


def symbol_texts(a):
    """A symbol's editable texts as stored on open: {field: text} (fields as symedit.edit_texts names them)."""
    if a["kind"] == "surface_finish":
        t = list(a.get("texts") or []) + [""] * 10
        return {str(i): t[i] for i in range(7)}
    if a["kind"] == "datum":
        return {"label": a.get("label") or ""}
    if a["kind"] == "gtol":
        out = {"tolerance": a.get("tolerance") or ""}
        out.update({str(i): d for i, d in enumerate(a.get("datums") or [])})
        from . import symedit
        if symedit.gtol_datum_on() and list(out) == ["tolerance", "0"]:
            out["1"] = ""   # a secondary datum can be added (symedit.gtol_datum_ok)
        return out
    return {}


def symbol_text_changes(obj, a):
    """{field: (old, new)} of the texts edited in FreeCAD on a symbol (empty when none)."""
    raw = getattr(obj, TEXT_PROP, "") if obj is not None else ""
    if not raw:
        return {}
    try:
        now = json.loads(raw)
    except ValueError:
        return {}
    old = symbol_texts(a)
    return {k: (old[k], now[k]) for k in old if k in now and now[k] != old[k]}


def _shift(obj):
    v = getattr(obj, SHIFT_PROP, None)
    try:
        return float(v.x), float(v.y)
    except Exception:
        return 0.0, 0.0


def _revdelete_on():
    from . import revdelete
    return revdelete.delete_on()


def apply_center_mark_deletes(raw, names):
    """The drawing bytes with the named center marks, center lines and revision tables deleted
    (cmarkedit.CenterMarkRefused, or centerlines.CenterLineRefused, a kind of it, when it cannot be). Center lines
    first (centerlines.delete), then revision tables (revdelete.delete), then center marks (cmarkedit.delete)."""
    from . import centerlines, cmarkedit
    if not names:
        return raw
    from ..sldasm import container
    lines = set(centerlines.names(container.parse(raw).get(cmarkedit.DEFINITION)))
    gone = [n for n in names if n in lines]
    if gone:
        raw = centerlines.delete(raw, gone)
    from . import annotations, revdelete
    revs = {t["name"] for t in annotations.tables(container.parse(raw).get(cmarkedit.DEFINITION))
            if t.get("kind") == "revision"}
    for n in [n for n in names if n in revs]:     # revision tables (revdelete.delete_on)
        try:
            raw = revdelete.delete(raw, n)
        except revdelete.RevisionTableRefused as exc:
            raise cmarkedit.CenterMarkRefused("revision table %s: %s" % (n, exc))
    rest = [n for n in names if n not in lines and n not in revs]
    return cmarkedit.delete(raw, rest) if rest else raw
