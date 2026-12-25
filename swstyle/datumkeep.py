# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a reference plane, axis, point or coordinate system keeps beside FreeCAD's attachment.

SolidWorks rebuilds reference geometry from every pick and value it was given. FreeCAD attaches a datum to some of
them only, so the rest is kept on the datum, in plain properties that stock FreeCAD leaves alone:

* Right after FreeCAD has rebuilt a datum, and before it rebuilds what stands on it, the datum is put where all its
  picks and values want it (settle). After the whole rebuild is too late: FreeCAD 26.3 refuses a rebuild asked for
  from its "recomputed" signal, so a sketch on a mid plane stayed one rebuild behind the plane.
* A datum that lost a pick, or whose picks no longer give it a place, stays where it is, with the red mark in the
  tree and a row in What's Wrong (problem).

A datum made by an older version stays as it is until it is edited: version(obj) tells them apart.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import json

import FreeCAD as App

GROUP = "FreeCAD references"
PICKS = ("Reference1", "Reference2", "Reference3")
DATA = "FwDatum"            # an axis's or point's picks and values; a plane has Constraints, a coordinate system FwAxes
STORES = {"plane": "Constraints", "cs": "FwAxes"}
PROBLEM = "FwDatumProblem"
VERSION = 2

KINDS = {
    "PartDesign::Plane": "plane", "Part::DatumPlane": "plane",
    "PartDesign::Line": "axis", "Part::DatumLine": "axis",
    "PartDesign::CoordinateSystem": "cs", "Part::LocalCoordinateSystem": "cs",
    "PartDesign::Point": "point", "Part::DatumPoint": "point",
}


# --------------------------------------------------------------------------- the picks and values
def data(obj):
    """What the datum keeps, as a dictionary ({} for one that keeps nothing)."""
    name = STORES.get(KINDS.get(obj.TypeId), DATA)
    try:
        return json.loads(getattr(obj, name, "") or "{}")
    except ValueError:
        return {}


def version(obj):
    return int(data(obj).get("v", 1))


def pick_of(obj, prop):
    """(object, sub) of a pick property, None when it holds nothing."""
    link = getattr(obj, prop, None)
    if not link or link[0] is None:
        return None
    return link[0], (link[1][0] if link[1] else "")


def put_pick(obj, prop, pick, text, hidden=True):
    if prop not in obj.PropertiesList:
        obj.addProperty("App::PropertyLinkSubGlobal", prop, GROUP, text)
        if hidden:
            obj.setEditorMode(prop, 2)
    setattr(obj, prop, (pick[0], [pick[1]] if pick[1] else []) if pick else None)


def put_text(obj, prop, value, text):
    if prop not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", prop, GROUP, text)
        obj.setEditorMode(prop, 2)
    if getattr(obj, prop) != value:
        setattr(obj, prop, value)


def remember(obj, picks, **values):
    """Keeps an axis's or a point's picks [(object, sub), ...] and values."""
    for i, prop in enumerate(PICKS):
        pick = picks[i] if i < len(picks) else None
        if pick is not None or prop in obj.PropertiesList:
            put_pick(obj, prop, pick, "Pick %d" % (i + 1))
    put_text(obj, DATA, json.dumps(dict(values, v=VERSION, picks=len(picks))), "The picks and values it was made from")
    say(obj, "")


def picks(obj):
    """The kept picks of an axis or a point, None in the place of one it lost."""
    gone = lost(obj)
    return [None if prop in gone else pick_of(obj, prop) for prop in PICKS[:int(data(obj).get("picks", 0))]]


# --------------------------------------------------------------------------- what went wrong
def _expected(obj):
    """The pick properties that must hold something."""
    kept = data(obj)
    kind = KINDS[obj.TypeId]
    if kind == "plane":
        return PICKS[:len(kept.get("refs") or ())]
    if kind == "cs":
        return tuple("FwAxis" + a for a in kept.get("axes") or ())
    return PICKS[:int(kept.get("picks", 0))]


def lost(obj):
    """The pick properties whose object or element is gone from the model (FreeCAD writes a gone element ?Face3)."""
    out = []
    for prop in _expected(obj):
        pick = pick_of(obj, prop)
        if pick is None or pick[1].split(".")[-1].startswith("?"):
            out.append(prop)
    return out


def say(obj, text):
    if PROBLEM in obj.PropertiesList or text:
        put_text(obj, PROBLEM, text, "Why its picks no longer give it a place")


def problem(obj):
    """What is wrong with a datum, "" when nothing is. FreeCAD itself says it when the attachment failed."""
    if obj.TypeId not in KINDS or "Invalid" in obj.State:
        return ""
    gone = lost(obj)
    if gone:
        return "%s of its references %s gone from the model. Edit it and select %s again." % (
            ("One", "is", "that reference") if len(gone) == 1 else (str(len(gone)), "are", "them"))
    return getattr(obj, PROBLEM, "")


# --------------------------------------------------------------------------- following the model
def _pages():
    from . import refaxis, refgeom2, refplane
    return [page for page in (refplane.current(), refaxis.current(), refgeom2.current()) if page is not None]


def _in_page(obj):
    """An open page is making or editing it: the page places it."""
    for page in _pages():
        held = [getattr(page, "editing", None), getattr(page, "line", None)]
        if any(o == obj for o in held + list(getattr(page, "planes", ())) + list(getattr(page, "made", ()))):
            return True
    return False


def settle(obj):
    """Puts a datum where all its picks and values want it; True when it moved."""
    kind = KINDS.get(obj.TypeId)
    if kind is None or "Invalid" in obj.State or _in_page(obj) or lost(obj):
        return False
    from . import refaxis, refgeom2, refplane
    place = {"plane": refplane.settle, "axis": refaxis.settle, "point": refgeom2.settle_point,
             "cs": refgeom2.settle_cs}[kind]
    text = ""
    try:
        moved = place(obj)
    except (RuntimeError, refplane.PlaneError, refaxis.AxisError) as error:
        moved, text = False, str(error)
    except Exception as _fw_err:
        _fw_log("datumkeep.py:settle", _fw_err)
        return False
    if version(obj) >= VERSION:
        say(obj, text)
    return moved


_rebuilding = set()


def follow(doc):
    """After a rebuild: what settle could not do in time is done, and rebuilt."""
    if doc.Name in _rebuilding or _pages():
        return
    from . import refgeom2
    moved = [obj.Name for obj in doc.Objects if settle(obj)]
    if refgeom2.follow_corners(doc) or moved:
        rebuild(doc)


def rebuild(doc):
    if getattr(doc, "Recomputing", False):
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda name=doc.Name: _rebuild_open(name))
    else:
        _rebuild(doc)


def _rebuild_open(name):
    if name in App.listDocuments():
        _rebuild(App.getDocument(name))


def _rebuild(doc):
    if doc.Name in _rebuilding:
        return
    _rebuilding.add(doc.Name)
    try:
        doc.recompute()
    finally:
        _rebuilding.discard(doc.Name)


class _Observer:
    def slotRecomputedObject(self, obj):
        try:
            if obj.TypeId in KINDS:
                settle(obj)
        except Exception as _fw_err:
            _fw_log("datumkeep.py:recomputed", _fw_err)

    def slotRecomputedDocument(self, doc):
        try:
            follow(doc)
        except Exception as _fw_err:
            _fw_log("datumkeep.py:follow", _fw_err)


# --------------------------------------------------------------------------- the tree and What's Wrong
def _problems(doc):
    return [(obj, text) for obj in doc.Objects if obj.TypeId in KINDS for text in [problem(obj)] if text]


def _patch():
    from . import fmtree, lostbind, rebuilderrors, whatswrong

    def failed(obj, _old=fmtree._failed):
        return _old(obj) or bool(problem(obj))
    fmtree._failed = failed

    def any_failed_now(doc, _old=fmtree._any_failed_now):
        return _old(doc) or bool(_problems(doc))
    fmtree._any_failed_now = any_failed_now

    def errors(doc, _old=whatswrong.errors):
        found = list(_old(doc))
        have = {obj.Name for obj, _text in found}
        found += [(obj, text) for obj, text in _problems(doc)
                  if obj.Name not in have and lostbind._row_wanted(whatswrong, obj)]
        order = {obj.Name: i for i, obj in enumerate(doc.Objects)}
        found.sort(key=lambda row: order.get(row[0].Name, 0))
        return found
    whatswrong.errors = errors

    def tooltip(obj, _old=rebuilderrors.tooltip):
        text = problem(obj)
        return "Rebuild error: " + text if text else _old(obj)
    rebuilderrors.tooltip = tooltip


_observer = None


def install():
    global _observer
    if _observer is not None:
        return
    _observer = _Observer()
    App.addDocumentObserver(_observer)
    if App.GuiUp:
        try:
            _patch()
        except Exception as _fw_err:
            _fw_log("datumkeep.py:patch", _fw_err)
