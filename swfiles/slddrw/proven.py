# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which changes Save As writes into a SOLIDWORKS drawing: only those SOLIDWORKS has been seen to open.

Each writer beside this file can store one kind of change. Some of them were checked by opening their files in SOLIDWORKS,
others only by comparing bytes with files SOLIDWORKS had saved, or not at all. stops() names the changes of the second
group, and fcbridge.save_as writes nothing when there is one. An unchanged drawing never comes here: it is copied.

Opened in SOLIDWORKS without an error (the names are those of the checks):
- a model or projected view moved: drwmove-e2e-01, drwannmove-e2e-01; with its notes: drw-e2e-18; with its symbols:
  opencheck-carry050-r3; with its balloons: opencheck-ballooncarry050
- the scale of a view with nothing made from it or attached to it: drw-e2e-11
- a model view turned: drwrot-e2e-01, drwrotnote-e2e-02; hidden or shown: drwhide-e2e-01; deleted: drwannedit-e2e-01
- a Right or Isometric view added: drw-e2e-02f-r4; a view projected below (drw-e2e-02e) or right of (drwannedit-e2e-01)
  the front view, third angle. (Detail and section views opened too, but with a parent at 1:1 only: adddetail.ENABLED)
- a note added, moved, deleted or given another text: drw-e2e-08, -09, -11, -15, -17, -19; its colour, its leader removed:
  drw-notefmt-open-01
- a dimension deleted, hidden, shown or given another text: drw-dimdel-open-01, drw-dimhide-open-01, drw-dimshow-open-01,
  drw-dimtext-fw-01
- a center mark, center line or revision table deleted: drwdetail-01, opencheck-ann050
- a balloon deleted, a surface finish symbol moved: opencheck-cells050
- the text of a revision table cell under the headings: opencheck-cells050, opencheck-hang050; a revision row added, a
  heading of the bill of materials: opencheck-ann050
- the text of a surface finish symbol, datum tag, tolerance frame or balloon: opencheck-sym050, opencheck-balloon050
"""

PARAM = "SlddrwUnprovenChanges"     # Mod/FreeWorks, off: write the changes stops() names as well (for a check)
SYMBOL_NAMES = {"surface_finish": "surface finish symbol", "datum": "datum tag", "gtol": "tolerance frame",
                "balloon": "balloon"}
DELETED = ("balloon",)              # kinds of symbol SOLIDWORKS opened a drawing without
MOVED = ("surface_finish",)         # ... and moved on their own, not with their view
TOLERANCE_TEXTS = ("tolerance", "1")            # the parts of a tolerance frame's text; "1" is the second datum
PROJECTED = ((0, -1, 0), (1, 0, 0))             # directions of an added projected view (third angle)


def unproven_on():
    try:
        from .. import params
        return params().GetBool(PARAM, False)
    except Exception:
        return False


def _views_with_notes(definition, layout):
    """Names of the views that hold notes of their own."""
    from . import delnote, symedit
    from .mfc import renumber
    r = renumber.walk(definition)
    spans = [(at, r.ends[i]) for i, (name, at) in r.objects.items() if name.endswith("View") and name != "moDrSheet"]
    found = set()
    for count_at, _items in delnote._view_note_items(r, definition, tuple(symedit.KINDS)):
        start, end = min((s for s in spans if s[0] <= count_at < s[1]), key=lambda s: s[1] - s[0], default=(0, 0))
        found |= {v["name"] for v in layout["views"] if v.get("record") is not None and start <= v["record"] < end}
    return found


def _attached(name, layout, noted):
    """What is attached to a view, in words: dimensions, notes, symbols."""
    rows = (("dimensions", layout.get("dimensions", [])), ("symbols", layout.get("symbols", [])))
    return [what for what, items in rows if any(item.get("view") == name for item in items)] \
        + (["notes"] if name in noted else [])


def _cells(kind, name, before, after):
    """Reasons for the changed cells of one table: before and after are {"B3": text}."""
    cell = {addr: (addr.rstrip("0123456789"), int(addr.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))) for addr in {**before, **after}}
    emptied = [a for a in sorted(after) if not after[a].strip() and before.get(a, "").strip()]
    if emptied:
        return ["the text of cell %s was removed" % a for a in emptied]
    if kind == "bom":           # its headings are the first row
        return ["cell %s of the bill of materials was changed" % a for a in sorted(after) if cell[a][1] > 1]
    rev = next((cell[a] for a, text in before.items() if text.strip().upper() == "REV."), None)
    if kind != "revision" or rev is None:
        return ["a cell of table %s was changed" % name]
    return ["%s %s of the revision table was changed" % ("REV." if cell[a][0] == rev[0] and cell[a][1] > rev[1] else
                                                        "heading", a)
            for a in sorted(after) if cell[a][1] <= rev[1] or (cell[a][0] == rev[0] and before.get(a))]


def stops(layout, definition, *, moves, scales, dims, deleted, added, labels, symbols, turned, shown):
    """What was changed and SOLIDWORKS has not been seen to open yet: a list of short reasons, empty when all is proven."""
    if unproven_on():
        return []
    out = []
    kinds = {v["name"]: v.get("kind") for v in layout["views"]}
    noted = set()
    if scales or deleted:
        try:
            noted = _views_with_notes(definition, layout)
        except Exception:       # a drawing the walk does not read: nothing is written into it at all
            noted = set(kinds)
    for name in moves:
        if kinds.get(name) not in ("model", "projected", "alternate"):
            out.append("the %s view %s was moved" % (kinds.get(name) or "", name))
        elif "dimensions" in _attached(name, layout, ()):
            out.append("view %s was moved, and it has dimensions" % name)
    for name in scales:
        made = [v["name"] for v in layout["views"] if v.get("parent") == name]
        if kinds.get(name) == "projected" and any(v["name"] == name and v.get("parent") in scales for v in layout["views"]):
            continue        # it follows the view it is projected from, which is named below
        held = _attached(name, layout, noted)
        if kinds.get(name) != "model" or made or held:
            why = " and it has %s" % " and ".join(held) if held else \
                " and %s made from it" % (", ".join(made) + (" is" if len(made) == 1 else " are")) if made else ""
            out.append("the scale of view %s was changed%s" % (name, why))
    for name in turned:
        if kinds.get(name) != "model":
            out.append("the %s view %s was turned" % (kinds.get(name) or "", name))
    for name in shown:
        if kinds.get(name) != "model":
            out.append("the %s view %s was hidden or shown" % (kinds.get(name) or "", name))
    for view in deleted:
        held = _attached(view["name"], layout, noted)
        if view.get("kind") != "model" or held:
            out.append("the %s view %s was deleted%s" % (view.get("kind") or "", view["name"],
                                                         " with its " + " and ".join(held) if held else ""))
    for view in added:
        if view.get("side") and tuple(view["direction"]) not in PROJECTED:
            out.append("a first angle view was added %s the front view"
                       % {"below": "below", "right": "right of"}.get(view["side"], "beside"))
    out += ["the text of dimension %s was moved" % name for name in dims]
    out += ["view %s was renamed to %s" % names for names in labels["renames"].items()]
    out += ["the letter of view %s was changed" % name for name, *_rest in labels["letters"]]
    what = {a["name"]: a.get("kind") for a in layout.get("symbols", [])}
    out += ["%s %s was deleted" % (SYMBOL_NAMES.get(what.get(name), "symbol"), name)
            for name in symbols.get("deletes", ()) if what.get(name) not in DELETED]
    out += ["%s %s was moved" % (SYMBOL_NAMES.get(what.get(name), "symbol"), name)
            for name in symbols.get("moves", ()) if what.get(name) not in MOVED]
    out += ["a datum letter of tolerance frame %s was changed" % name
            for name, texts in symbols.get("texts", {}).items()
            if what.get(name) == "gtol" and not set(map(str, texts)) <= set(TOLERANCE_TEXTS)]
    for table in symbols.get("cells", ()):
        out += _cells(*table)
    return out
