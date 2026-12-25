# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the revision table's ZONE column follows the revision symbols.

In SolidWorks the ZONE of a revision row is filled for you: place the revision's symbol (Add Revision drops one on
the cursor) and its row's ZONE gets the sheet zone the symbol sits in ("B3", from the sheet format's zones); move
the symbol and the zone changes with it. Here ZONE was always left empty: every revision row had to have its
zone typed in by hand, and a symbol moved later left a wrong zone behind.

On, on the sheet tick (drawattach.follow_scale) each revision table's rows get, in ZONE, the zones of the
revision symbols of that revision (SWRevision) on the table's sheet, in order, one each ("B3, C5"); with a See Sheet 1
or Linked table, a symbol on another sheet adds its zone with its sheet number ("2/B3"); an Independent table
takes its own sheet's symbols only. A ZONE typed in by hand (one
that is not what was last filled in) is kept as typed; emptying the cell lets it follow again. A filled in ZONE goes
when its last symbol is deleted. A symbol moved, deleted or renamed by the user is followed in the same Undo step
(drawtables._ZoneObserver); the tick is for the rest.

The Revision Table PM's "Auto-update zone cells" turns it off for one table (set_following).

On by default. Switch: Preferences parameter "RevisionTableZones" (Mod/FreeWorks/Drawings) =
True, read live (off: nothing is filled or changed). install() (drawannot calls it when it loads) wraps
drawattach.follow_scale.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "RevisionTableZones"
AUTO = "SWRevZoneAuto"            # on a revision table: {rev: the ZONE text last filled in}
ZONE_COL, REV_COL = 0, 1

_FW_SEEN = set()
_SIGS = {}


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def _page_of(o):
    return next((p for p in getattr(o, "InList", ()) or () if p.TypeId == "TechDraw::DrawPage"), None)


def symbols(doc):
    """[(revision, page, x, y)] of the drawing's revision symbols."""
    out = []
    for o in doc.Objects:
        if o.TypeId != "TechDraw::DrawViewSymbol" or "SWRevision" not in getattr(o, "PropertiesList", ()):
            continue
        p = _page_of(o)
        if p is None:
            continue
        out.append((str(o.SWRevision).strip(), p, float(o.X), float(o.Y)))
    return out


def zones_of(rev, page, syms, sheet_no, zone_at, others=True):
    """The ZONE text of revision rev for a table on page: its symbols' zones, left to right, top down."""
    here, there = [], []
    for r, p, x, y in syms:
        if r != rev or (p is not page and not others):
            continue
        try:
            z = zone_at(p, x, y)
        except Exception as error:
            _fw_log("drawrevzone zone", error)
            continue
        if p is page:
            here.append((-y, x, z))
        else:
            there.append((sheet_no(p), -y, x, "%d/%s" % (sheet_no(p), z)))
    out = []
    for item in sorted(here) + sorted(there):
        if item[-1] not in out:
            out.append(item[-1])
    return ", ".join(out)


def following(t):
    """Whether table t's ZONE cells are filled in (the PM's Auto-update zone cells)."""
    return getattr(t, AUTO, "") != "null"


def set_following(t, on):
    if following(t) == on and AUTO in t.PropertiesList:
        return
    filled = None
    if on:                          # what a revision with symbols shows now is not the user's own text any more
        from . import drawtables as DT
        have = {r for r, _p, _x, _y in symbols(t.Document)}
        filled = {r[REV_COL].strip(): r[ZONE_COL].strip() for r in DT.rows_of(t)[1:] if r[REV_COL].strip() in have}
    _set_auto(t, filled)


def _auto(t):
    try:
        return json.loads(getattr(t, AUTO, "") or "{}") if AUTO in t.PropertiesList else {}
    except ValueError:
        return {}


def _set_auto(t, data):
    if AUTO not in t.PropertiesList:
        t.addProperty("App::PropertyString", AUTO, "FreeCAD", "the ZONE texts filled in from revision symbols")
        try:
            t.setPropertyStatus(AUTO, ["Hidden"])
        except Exception as error:
            _fw_log("drawrevzone hide", error)
    text = json.dumps(data, sort_keys=True)
    if getattr(t, AUTO) != text:
        setattr(t, AUTO, text)


def fill(t, page, syms, sheet_no, zone_at, rows):
    """rows with ZONE filled for t (on page); None when nothing changes."""
    auto = _auto(t)
    out = [list(r) for r in rows]
    changed = False
    for r in out[1:]:
        if len(r) <= REV_COL:
            continue
        rev = str(r[REV_COL]).strip()
        if not rev:
            continue
        now = str(r[ZONE_COL]).strip()
        if now and now != auto.get(rev, ""):
            continue                              # typed in by hand: kept
        z = zones_of(rev, page, syms, sheet_no, zone_at,
                     getattr(t, "SWRevMultiSheet", "See Sheet 1") in ("See Sheet 1", "Linked"))
        if not z and rev not in auto:
            continue
        if z != now:
            r[ZONE_COL] = z
            changed = True
        auto[rev] = z
        if not z:
            del auto[rev]
    _set_auto(t, auto)
    return out if changed else None


def follow(doc):
    """Every revision table's ZONE brought up to date. Returns the tables changed."""
    from . import drawtables as DT, drawsheet as DS
    syms = symbols(doc)
    tables = [t for t in DT.revision_tables(doc) if following(t) and (syms or _auto(t))]
    if not tables:
        return []
    sig = (tuple((r, p.Name, round(x, 6), round(y, 6)) for r, p, x, y in syms),
           tuple((t.Name, json.dumps(DT.rows_of(t))) for t in tables))
    if _SIGS.get(doc.Name) == sig:
        return []
    order = DS.pages(doc)
    sheet_no = lambda p: order.index(p) + 1 if p in order else 0
    changed = []
    for t in tables:
        page = _page_of(t)
        if page is None:
            continue
        try:
            rows = fill(t, page, syms, sheet_no, DS.zone_at, DT.rows_of(t))
            if rows is not None:
                DT.set_rows(t, rows, DT.REV_WIDTHS)
                changed.append(t)
        except Exception as error:
            _fw_log("drawrevzone fill", error)
    _SIGS[doc.Name] = (sig[0], tuple((t.Name, json.dumps(DT.rows_of(t))) for t in tables)) if changed else sig
    return changed


def install(DA):
    if getattr(DA, "_fw_rev_zone", False):
        return
    from . import drawattach as AT
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        if enabled():
            try:
                changed = list(changed or []) + follow(doc)
            except Exception as error:
                _fw_log("drawrevzone follow", error)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_rev_zone = True
