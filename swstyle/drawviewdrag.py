# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a drawing view dragged in the FeatureManager tree onto another sheet's row moves to that sheet,
with its dimensions, balloons and the annotations attached to it (one undo step). The pointer's tag says where it
goes ("Move to Sheet2").

Before this, view rows could not be dragged at all, so the only way to put a view on another sheet was to cut and
paste it. drawattach.move_to_sheet (which does the moving) was there but nothing called it.

Off by default until the PC check passes: Preferences parameter "DrawingViewTreeDrag" (Mod/FreeWorks/Drawings) =
True. fmtree.py asks this module about view rows in flags(), _can_drop() and dropMimeData().

Moved: a model view, projected, auxiliary, section or detail view, and a projection group (with all its views,
their dimensions, balloons and attached annotations). One member of a projection group does not drag by itself:
TechDraw keeps a group's views together (drag the group's row).
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DrawingViewTreeDrag"

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def page_of(o):
    for p in getattr(o, "InList", []) or []:
        if p.TypeId == "TechDraw::DrawPage":
            return p
    return None


def movable(o):
    """A drawing view that can go to another sheet by itself."""
    try:
        if o.TypeId == "TechDraw::DrawProjGroup":
            return page_of(o) is not None
        if not o.isDerivedFrom("TechDraw::DrawViewPart") or o.TypeId == "TechDraw::DrawProjGroupItem":
            return False
        return page_of(o) is not None
    except Exception:
        return False


def flags(obj, flags):
    """fmtree's flags for a row of obj: a view drags, a sheet takes a drop."""
    from PySide import QtCore
    if not enabled() or obj is None:
        return flags
    try:
        if obj.TypeId == "TechDraw::DrawPage":
            return flags | QtCore.Qt.ItemIsDropEnabled
        if movable(obj):
            return flags | QtCore.Qt.ItemIsDragEnabled
    except Exception as error:
        _fw_log("drawviewdrag flags", error)
    return flags


def target(objs, obj):
    """The sheet a drop of objs onto the row of obj moves them to, else None. None too when objs are not all
    views (the tree's own drops then go on as before)."""
    if not enabled() or not objs or obj is None or getattr(obj, "TypeId", "") != "TechDraw::DrawPage":
        return None
    if not all(movable(o) for o in objs):
        return None
    if all(page_of(o) is obj for o in objs):
        return None
    return obj


def can_drop(objs, obj):
    """(True, the pointer's tag) for a view drop onto a sheet, (False, "") for views dropped elsewhere, None when
    this is not a view drop."""
    if not enabled() or not objs or not all(movable(o) for o in objs):
        return None
    page = target(objs, obj)
    if page is None:
        return False, ""
    return True, "Move to " + (getattr(page, "Label", "") or page.Name)


def _deps(v, old):
    """The dimensions and balloons on sheet old that point into view v."""
    out = []
    for o in v.InList:
        if o not in out and page_of(o) is old and (o.isDerivedFrom("TechDraw::DrawViewDimension") or
                                                   o.isDerivedFrom("TechDraw::DrawViewBalloon")):
            out.append(o)
    return out


def move_group(g, page):
    """Projection group g onto sheet page: the group, each of its views that the old sheet also lists, their
    dimensions and balloons, and the annotations attached to any of them. Returns the objects moved."""
    from . import drawattach
    old = page_of(g)
    if old is None or old is page:
        return []
    items = [v for v in (getattr(g, "Views", []) or []) if v is not None]
    deps = []
    for v in [g] + items:
        for o in _deps(v, old):
            if o not in deps:
                deps.append(o)
    listed = [v for v in items if v in (old.Views or [])]
    moved = [g]
    old.removeView(g)
    page.addView(g)
    for v in listed:                    # TechDraw can list a group's views on the sheet as well: they go too
        if v in (old.Views or []):
            old.removeView(v)
        if v not in (page.Views or []):
            page.addView(v)
        moved.append(v)
    for o in deps:
        old.removeView(o)
        page.addView(o)
        moved.append(o)
    names = {o.Name for o in [g] + items}
    for o in page.Document.Objects:
        if getattr(o, "SWAttachedTo", "") in names:
            try:
                if drawattach._same_sheet(o, page.Document.getObject(o.SWAttachedTo)):
                    moved.append(o)
            except Exception as error:
                _fw_log("drawviewdrag attached", error)
    page.Document.recompute()
    return moved


def drop(objs, page):
    """objs moved onto sheet page in one undo step. Returns what moved."""
    from . import drawattach
    doc = page.Document
    doc.openTransaction("Move View to Sheet")
    try:
        todo = [o for o in objs if page_of(o) is not page]
        moved = []
        for g in [o for o in todo if o.TypeId == "TechDraw::DrawProjGroup"]:
            moved += move_group(g, page)
        moved += drawattach.move_to_sheet([o for o in todo if o.TypeId != "TechDraw::DrawProjGroup"], page)
    except BaseException:
        doc.abortTransaction()
        raise
    doc.commitTransaction()
    return moved
