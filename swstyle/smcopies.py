# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sheet metal features in Mirror, the patterns and the flat pattern of what they copied.

An edge flange, a hem, a gusset or a form has no material of its own to copy (AddSubShape), as a boss or a cut has:
it works on the sheet. A copy of one is what the sheet gained and lost at it, moved. Mirror and the patterns ask
material() for that; the flat pattern asks copies() where the copies stand, because some features (forms, gussets,
welded corners, bends with their own allowance) are not simply unfolded with the sheet.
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

import FreeCAD as App

# proxies of the features that add to the sheet or take away from it, and leave the rest where it is
CHANGES = ("SMBaseBend", "SMBendWall", "SMHem", "SWMiterFlange", "SWSweptFlange", "SWGusset", "SWFormFeature", "SWStamp",
           "SWVent", "SWTabAndSlot", "SWSlots", "SWCornerRelief", "CornerTrim", "SWClosedCorner",
           "SWWeldedCorner", "SWRip")
# and of those that bend or straighten it: there is nothing of theirs to put anywhere else
MOVES = ("SMFoldWall", "SWJog", "SWUnfold", "SWFold", "SWInsertBends", "SWConvertSolid", "SWCrossBreak", "SWLoftedBend")
_kept = {}          # (document, feature) -> (shape before, shape after, gained, lost)


def _proxy(obj):
    return type(getattr(obj, "Proxy", None)).__name__


def changes(obj):
    """A sheet metal feature that Mirror and the patterns can copy."""
    return _proxy(obj) in CHANGES and getattr(obj, "BaseFeature", None) is not None and not hasattr(obj, "AddSubShape")


def moves(obj):
    """A sheet metal feature that cannot be copied: it moves the sheet, or is the sheet."""
    return _proxy(obj) in MOVES or _proxy(obj) in CHANGES and getattr(obj, "BaseFeature", None) is None


def cut_of(obj):
    """The cut a Normal Cut squares, which is copied with it: the one whose Normal cut option it does, else the cut
    right before it."""
    if _proxy(obj) != "SWNormalCut":
        return None
    from . import patterns, smnormalcut
    cut, before = smnormalcut.owner(obj), obj.BaseFeature
    if cut is None and before is not None and hasattr(before, "AddSubShape") and patterns._subtractive(before):
        cut = before
    return cut


def squared_by(cut):
    """The Normal Cut that does the cut's Normal cut option, or None."""
    from . import smextrude
    found = smextrude.normal_cut_of(cut)
    return found if found is not None and not getattr(found, "Suppressed", False) else None


def copied(obj):
    """A sheet metal feature that Mirror and the patterns take."""
    return changes(obj) or cut_of(obj) is not None


def is_option(obj):
    """A Normal Cut that is a cut's Normal cut option: it has no row of its own."""
    cut = cut_of(obj)
    return cut is not None and squared_by(cut) is obj


def why_not(obj):
    """Why Mirror and the patterns do not take this sheet metal feature, or ""."""
    if moves(obj):
        return "%s shapes the sheet itself, so it cannot be copied alone. Select the body instead." % obj.Label
    if _proxy(obj) == "SWNormalCut" and cut_of(obj) is None:
        return "%s can be copied only with the cut it squares, right before it." % obj.Label
    return ""


def refused(obj):
    """True for a feature that a Features box does not take, with the reason in the status bar."""
    why = why_not(obj)
    if why and App.GuiUp:
        import FreeCADGui as Gui
        from PySide import QtCore
        # after the page's rebuild: FreeCAD's progress bar clears the line
        QtCore.QTimer.singleShot(0, lambda: Gui.getMainWindow().statusBar().showMessage(why, 5000))
    return bool(why)


def pieces(obj):
    """(what the sheet gained at the feature, what it lost), kept until one of the two shapes changes."""
    from .smnormalcut import baked
    before, after = obj.BaseFeature.Shape, obj.Shape
    key = (obj.Document.Name, obj.Name)
    kept = _kept.get(key)
    if kept is None or not (kept[0].isSame(before) and kept[1].isSame(after)):
        if len(_kept) > 200:
            _kept.clear()
        b, a = baked(before), baked(after)
        kept = _kept[key] = before, after, a.cut(b), b.cut(a)
    return kept[2:]


def material(features):
    """[(shape, subtractive)] of all that these features changed. A copy has everything added first and then taken away,
    so what a later one took from an earlier one, or put back, is settled here."""
    order = {}
    for obj in features:
        if obj.Shape.isNull() or obj.BaseFeature.Shape.isNull():
            raise RuntimeError("%s has no shape to copy." % obj.Label)
        body = obj.getParentGeoFeatureGroup()
        order[obj] = body.Group.index(obj) if body is not None and obj in body.Group else 0
    steps = []
    for obj in sorted(order, key=order.get):
        gained, lost = ([s for s in shape.Solids if s.Volume > 1e-9] for shape in pieces(obj))
        for before in steps:
            before[0] = _less(before[0], lost)
            before[1] = _less(before[1], gained)
        steps.append([gained, lost])
    return [(solid, False) for gained, _lost in steps for solid in gained] + \
        [(solid, True) for _gained, lost in steps for solid in lost]


def _less(solids, tools):
    out = []
    for solid in solids:
        near = [t for t in tools if t.BoundBox.intersect(solid.BoundBox)]
        out += [s for s in solid.cut(near).Solids if s.Volume > 1e-9] if near else [solid]
    return out


# --------------------------------------------------------------------------- where the copies stand
def _sources(copier, done):
    """{feature: [where it stands, as moves from its own place]} of what the pattern or mirror copies."""
    from . import patterns, threadcopies
    if threadcopies._whole(copier) or getattr(copier, "Bodies", None):
        return done["all"]
    out = {}
    for obj in list(getattr(copier, "Originals", None) or []) + list(getattr(copier, "Features", None) or []):
        found = done.get(obj.Name, {}) if patterns.is_copier(obj) else {obj: [App.Matrix()]} if changes(obj) else {}
        for feature, places in found.items():
            out.setdefault(feature, []).extend(places)
    return out


def copies(body):
    """[(feature, Matrix, copier)] of every copy of a sheet metal feature that a pattern or mirror of the body made."""
    from . import patterns, threadcopies
    made, done = [], {"all": {}}
    for obj in body.Group:
        if changes(obj):
            done["all"][obj] = [App.Matrix()]
        elif patterns.is_copier(obj) and "Invalid" not in obj.State and not getattr(obj, "Suppressed", False):
            try:
                found = _sources(obj, done)
                if found:
                    ways = [m for _key, m in threadcopies._matrices(obj)]
                    new = {f: [m.multiply(at) for m in ways for at in places] for f, places in found.items()}
                    done[obj.Name] = {f: places + new[f] for f, places in found.items()}
                    for f, places in new.items():
                        made += [(f, m, obj) for m in places]
                        done["all"][f] = done["all"].get(f, []) + places
            except Exception as error:
                _fw_log("smcopies.py:copies", error)
        if obj is body.Tip:
            break
    return made


def standing(body, wanted):
    """[(feature, Matrix, the feature that put it there)] of the features that pass wanted, itself and its copies."""
    own = [o for o in body.Group if wanted(o) and getattr(o, "BaseFeature", None) is not None
           and "Invalid" not in o.State and not o.Shape.isNull()]
    return [(o, App.Matrix(), o) for o in own] + ([c for c in copies(body) if c[0] in own] if own else [])


def cuts(copier):
    """The tools of the holes and cuts that a pattern or mirror copied, where the copies are."""
    from . import patterns, threadcopies
    from .smnormalcut import baked
    seeds = [baked(patterns._tool_shape(f)) for f in getattr(copier, "Features", None) or []
             if hasattr(f, "AddSubShape") and patterns._subtractive(f) and not patterns.is_dressup(f)
             and not patterns.is_copier(f) and not f.AddSubShape.isNull()]
    return [put(s, m) for _key, m in threadcopies._matrices(copier) for s in seeds] if seeds else []


def put(shape, matrix):
    """shape in one of those places."""
    if matrix == App.Matrix():
        return shape
    out = shape.copy()
    out.transformShape(matrix, True)
    return out


def turned(vector, matrix):
    """A direction in one of those places."""
    return matrix.multVec(vector) - matrix.multVec(App.Vector())
