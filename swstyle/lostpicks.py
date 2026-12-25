# SPDX-License-Identifier: LGPL-2.1-or-later
"""A pattern or mirror whose direction, axis, plane, curve or seed was deleted is shown as an error.

FreeCAD's Linear Pattern without a direction (its sketch or edge was deleted) is "valid": it hands on the part
before it, so the copies are gone and nothing says so. FreeWorks' own patterns did the same for Direction 2, the
mirror planes, a curve, a points sketch and the table's coordinate system. SOLIDWORKS marks the pattern and waits
for a new pick.

When an object goes, each pattern or mirror that used it as the only pick of a box gets FwLostPicks (saved with
the file, part of the same undo step). While that box stays empty the feature has the red mark in the tree, an
Error row in What's Wrong and the text in its tooltip, and FreeWorks' own features refuse to rebuild. A new pick,
or Undo of the delete, ends it. A box that may be empty (Direction 2, the secondary plane) is settled by OK on the
feature's page too: the user has seen it empty.

A sketch whose plane was deleted stays where it was, and so does what is built on a patterned plane that its pattern does
not make any more (refpattern.gone). FreeCAD calls both valid; they have the same marks.
"""

import FreeCAD as App

PROP = "FwLostPicks"
SKETCH = "Sketcher::SketchObject"

# FreeCAD's own features: {type: {property: what its page calls it}}
STOCK = {
    "PartDesign::LinearPattern": {"Direction": "Direction 1", "Direction2": "Direction 2",
                                  "Originals": "Features to Pattern"},
    "PartDesign::PolarPattern": {"Axis": "pattern axis", "Originals": "Features to Pattern"},
    "PartDesign::Mirrored": {"MirrorPlane": "mirror plane", "Originals": "Features to Mirror"},
}
# FreeWorks' own patterns and mirror: {SWStyleKind: {property: what its page calls it}}
_WHAT = {"Features": "Features to Pattern", "Faces": "Faces to Pattern", "Bodies": "Bodies to Pattern"}
_SCOPED = dict(_WHAT, ScopeBodies="Feature Scope body")
OWN = {
    "LinearPattern": dict(_WHAT, Direction1="Direction 1", Direction2="Direction 2",
                          Reference1="Direction 1 reference", Reference2="Direction 2 reference",
                          SeedReference1="Direction 1 seed reference", SeedReference2="Direction 2 seed reference"),
    "CircularPattern": dict(_WHAT, Axis="pattern axis"),
    "Mirror": {"Plane": "mirror plane", "Plane2": "secondary plane", "Features": "Features to Mirror",
               "Faces": "Faces to Mirror", "Bodies": "Bodies to Mirror"},
    "CurveDrivenPattern": dict(_SCOPED, Curve="Direction 1", Curve2="Direction 2", FaceNormal="Face normal"),
    "SketchDrivenPattern": dict(_SCOPED, Sketch="Reference sketch", RefPoint="Reference vertex"),
    "TableDrivenPattern": dict(_SCOPED, CoordinateSystem="Coordinate system", RefPoint="Reference vertex"),
    "FillPattern": dict(_SCOPED, Boundary="Fill boundary", Direction="Pattern direction",
                        SeedPoint="Vertex or sketch point"),
}
# a box that counts only while its option is on
_USED = {
    "Direction2": lambda o: getattr(o, "UseDirection2", True) and getattr(o, "Occurrences2", 2) > 1,
    "Curve2": lambda o: o.UseDirection2,
    "Reference1": lambda o: o.Mode1 == "Up to reference",
    "Reference2": lambda o: o.UseDirection2 and o.Mode2 == "Up to reference",
    "SeedReference1": lambda o: o.Mode1 == "Up to reference" and o.RefFrom1 == "Selected reference",
    "SeedReference2": lambda o: o.UseDirection2 and o.Mode2 == "Up to reference"
    and o.RefFrom2 == "Selected reference",
    "RefPoint": lambda o: o.ReferencePoint == "Selected point",
    "SeedPoint": lambda o: o.Seed == "Create seed cut",
    "ScopeBodies": lambda o: _scope_picks(o),
    "AttachmentSupport": lambda o: o.MapMode != "Deactivated",
}
# boxes whose picks make one outline, one curve or one scope together: one gone changes it
_TOGETHER = ("Boundary", "Curve", "Curve2", "ScopeBodies")
_obs = [None]


def _scope_picks(obj):
    from . import patternscope
    return patternscope.selecting(obj)


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD lostpicks %s: %s\n" % (site, err))
    except Exception:
        pass


def _fields(obj):
    """{property: label} of the pick boxes of a pattern or mirror, {} for anything else."""
    try:
        if obj.TypeId == SKETCH:
            return {"AttachmentSupport": "sketch plane"}
        kind = getattr(obj, "SWStyleKind", None) if obj.TypeId.endswith("Python") else None
        return OWN.get(kind, {}) if kind else STOCK.get(obj.TypeId, {})
    except Exception:
        return {}


def _targets(value):
    """The objects a link property names."""
    if not value:
        return []
    if isinstance(value, App.DocumentObject):
        return [value]
    if isinstance(value, tuple) and value and isinstance(value[0], App.DocumentObject):
        return [value[0]]
    out = []
    for item in value if isinstance(value, (list, tuple)) else []:
        out += _targets(item)
    return out


def _gone_element(value):
    """True when a picked face, edge or point is no longer on its object."""
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], App.DocumentObject):
        subs = [value[1]] if isinstance(value[1], str) else list(value[1] or [])
        for sub in subs:
            element = sub.rsplit(".", 1)[-1]
            if element.startswith("?"):
                return True
            if element.startswith(("Edge", "Face", "Vertex")):
                try:
                    found = value[0].getSubObject(sub)
                except Exception:
                    found = None
                if found is None or found.isNull():
                    return True
        return False
    return any(_gone_element(v) for v in value) if isinstance(value, list) else False


def _adrift(value):
    """True when FreeCAD could not find a picked face, edge or point again ("?Face11"). Its number belongs to
    another face now, so nothing may be built on it."""
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], App.DocumentObject):
        subs = [value[1]] if isinstance(value[1], str) else list(value[1] or [])
        return any(sub.rsplit(".", 1)[-1].startswith("?") for sub in subs)
    return any(_adrift(v) for v in value) if isinstance(value, list) else False


def _marks(obj):
    """{property: label of what was deleted}."""
    out = {}
    for row in getattr(obj, PROP, None) or []:
        name, _sep, gone = row.partition("|")
        out[name] = gone
    return out


def _used(obj, name):
    try:
        return bool(_USED[name](obj)) if name in _USED else True
    except Exception:
        return True


def adrift(obj):
    """The boxes of a FreeWorks pattern or mirror with a pick FreeCAD could not find again."""
    if not getattr(obj, "SWStyleKind", None):
        return []           # FreeCAD's own patterns refuse such a pick themselves
    return [label for n, label in _fields(obj).items() if _used(obj, n) and _adrift(getattr(obj, n, None))]


def _gone_copies(obj):
    """The patterned planes, axes and points obj is built on that their pattern does not make any more."""
    from . import refpattern
    if obj.TypeId == "PartDesign::Body":
        return []
    return [o for o in obj.OutList if refpattern.gone(o)]


def lost(obj):
    """[(what the box is called, label of what was deleted or "")] for the boxes that lost their pick."""
    try:
        from . import multibody
        if multibody.scope_gone(obj):       # an extrude, a cut, a pattern...: its hidden step failed, not the feature
            return [("Feature Scope body", "")]
        if getattr(obj, "Suppressed", False):
            return []
        copies = _gone_copies(obj)
        if copies:
            return [("", c.Label) for c in copies]
        fields = _fields(obj)
        if not fields:
            return []
        marks = _marks(obj)
        out = [(fields[n], gone) for n, gone in marks.items()
               if n in fields and _used(obj, n) and (n in _TOGETHER or not _targets(getattr(obj, n, None)))]
        if not out and obj.TypeId in ("PartDesign::LinearPattern", "PartDesign::PolarPattern"):
            # saved before the marks: more than one instance needs a direction, FreeCAD makes none and says nothing
            name = "Direction" if obj.TypeId == "PartDesign::LinearPattern" else "Axis"
            if int(obj.Occurrences) > 1 and not _targets(getattr(obj, name)):
                out.append((fields[name], ""))
            elif name == "Direction" and int(getattr(obj, "Occurrences2", 1)) > 1 and not _targets(obj.Direction2):
                out.append((fields["Direction2"], ""))
        if not out:
            out = [(label, "") for label in adrift(obj)]
        if not out and "Invalid" in obj.State and obj.TypeId != SKETCH:
            # the object is there, its edge or face is not: FreeCAD's own words are "gp_Dir() - input vector..."
            out = [(label, "") for n, label in fields.items() if _used(obj, n) and _gone_element(getattr(obj, n, None))]
        return out
    except Exception as err:
        _fw_log("lost", err)
        return []


def _is_step(obj):
    """The hidden step after a feature that keeps its Merge result and Feature Scope (multibody.py)."""
    from . import multibody
    return getattr(getattr(obj, "Proxy", None), "Type", None) == multibody.NOMERGE_TYPE


def text(obj):
    """What the tree's tooltip, What's Wrong and the rebuild say, or ""."""
    gone = lost(obj)
    if not gone:
        return ""
    again = "Right-click %s, Edit Sketch Plane, and pick a plane or face again." % obj.Label if obj.TypeId == SKETCH \
        else "Edit %s and select it again." % obj.Label
    if not gone[0][0]:
        from . import refpattern
        copy = _gone_copies(obj)[0]
        name = refpattern.pattern_of(copy).Label
        return "%s is missing: %s does not make this copy any more. Change %s, or: %s" % (copy.Label, name, name, again)
    what = "; ".join("%s is missing%s" % (label, " (%s was deleted)" % name if name else "") for label, name in gone)
    return "%s. %s" % (what[0].upper() + what[1:], again)


def short(obj):
    """What the yellow mark says: a pattern or mirror whose copies are not the whole of what it copies (one from an older file, or
    one of a fillet without its boss), a 3D sketch with a relation to a corner, edge or face of the part that is gone."""
    from . import patterns, sketch3d
    if obj is not None and sketch3d.lost_refs(obj):
        return "A corner, edge or face this 3D sketch is tied to is gone. The sketch stays where it was. Edit %s and " \
               "delete or replace the relation." % obj.Label
    name = patterns.left_out(obj) if obj is not None else ""
    return "It copies only a part of %s. Edit %s and select %s again to copy all of it." % (name, obj.Label, name) \
        if name else _unlike(obj) or _alone(obj)


def _alone(obj):
    """A fillet picked without the boss it is on."""
    note = alone_note(obj)
    return note.replace(" Select ", " Edit %s and select " % obj.Label) if note else ""


def alone_note(obj):
    """The same on the page, where the feature can be selected."""
    from . import patterns
    found = patterns.alone(obj) if obj is not None else None
    if not found:
        return ""
    return "%s is on none of the copies. Select %s too." % (
        found[0], "%s, the feature it is on," % found[1] if found[1] else "the feature it is on")


def _unlike(obj):
    from . import patterns
    name = patterns.unlike(obj) if obj is not None else ""
    return "Its copies of %s are not like %s. Edit %s, take %s out of its list and select it again to make them right." % (
        name, name, obj.Label, name) if name else ""


def _put(obj, rows):
    if PROP not in obj.PropertiesList:
        if not rows:
            return
        obj.addProperty("App::PropertyStringList", PROP, "Base", "Picks whose object was deleted: select them again",
                        0, False, True)
    if list(getattr(obj, PROP)) != rows:
        setattr(obj, PROP, rows)


def settle(obj):
    """OK on the feature's page: a box still empty now is empty on purpose."""
    try:
        if obj is not None and getattr(obj, PROP, None):
            _put(obj, [])
    except Exception as err:
        _fw_log("settle", err)


def _page_open(obj):
    """The feature's page is open, or about to be (the pages draw their first preview before they show)."""
    from . import mirrorpm, patternpm, pickwait
    return pickwait._in_pm(obj) or any(getattr(page, "edited", None) is obj
                                       for page in (patternpm.current(), mirrorpm.current()))


def checked(compute):
    """A Spec's compute that refuses to build while a pick is lost (with its page open an empty box waits, but a
    face that is gone is still an error: the number it had is another face now)."""
    def run(obj, base):
        words = text(obj)
        if words and (adrift(obj) or not (App.GuiUp and _page_open(obj))):
            raise RuntimeError(words)
        return compute(obj, base)
    run.freeworks_lostpicks = compute
    return run


class _Observer(object):
    def slotDeletedObject(self, obj):
        """Its links are still there: note which boxes held this object alone."""
        try:
            doc = obj.Document
            if doc is None or getattr(doc, "Restoring", False) or getattr(doc, "Transacting", False):
                return          # Undo and Redo bring the marks of their own step
            users = [o for o in obj.InList if _fields(o)]
        except Exception:
            return
        for user in users:
            try:
                rows = _marks(user)
                for name in _fields(user):
                    targets = _targets(getattr(user, name, None))
                    if (targets and _used(user, name)
                            and (obj in targets if name in _TOGETHER else all(t is obj for t in targets))):
                        rows[name] = obj.Label
                _put(user, ["%s|%s" % row for row in rows.items()])
            except Exception as err:
                _fw_log("deleted", err)


class _EditWatch(object):
    def slotResetEdit(self, vp):
        """Cancel leaves the part as it was: the preview went on without the lost pick."""
        from . import multibody
        try:
            obj = vp.Object
            if not lost(obj) or obj.TypeId in STOCK or multibody.scope_gone(obj):
                return
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda d=obj.Document.Name, n=obj.Name: _rebuild(d, n))
        except Exception as err:
            _fw_log("reset edit", err)


def _rebuild(doc_name, name):
    try:
        obj = App.getDocument(doc_name).getObject(name)
        if obj is not None and lost(obj) and obj.isValid() and not _page_open(obj):
            obj.touch()
            obj.Document.recompute()
    except Exception as err:
        _fw_log("rebuild", err)


def _patch():
    """The red mark, the tooltip and What's Wrong's Error row; the yellow mark and Warning row of short()."""
    from . import fmtree, rebuilderrors, whatswrong
    from .lostbind import _row_wanted
    if not getattr(fmtree._failed, "_fw_lostpicks", False):
        def failed(obj, _old=fmtree._failed):
            return _old(obj) or (obj is not None and bool(lost(obj)))
        for name in ("_fw_lostbind",):
            setattr(failed, name, getattr(fmtree._failed, name, False))
        failed._fw_lostpicks = True
        fmtree._failed = failed
    if not getattr(fmtree._any_failed_now, "_fw_lostpicks", False):
        def any_failed_now(doc, _old=fmtree._any_failed_now):
            return _old(doc) or any(lost(o) for o in doc.Objects)
        any_failed_now._fw_lostbind = getattr(fmtree._any_failed_now, "_fw_lostbind", False)
        any_failed_now._fw_lostpicks = True
        fmtree._any_failed_now = any_failed_now
    if not getattr(whatswrong.errors, "_fw_lostpicks", False):
        def errors(doc, _old=whatswrong.errors):
            found = [(o, text(o) or t) for o, t in _old(doc)
                     if not (_is_step(o) and lost(o.Source))]       # the feature itself has that row
            have = {o.Name for o, _t in found}
            more = [(o, text(o)) for o in doc.Objects if o.Name not in have and lost(o) and _row_wanted(whatswrong, o)]
            if more:
                order = {o.Name: i for i, o in enumerate(doc.Objects)}
                found = sorted(found + more, key=lambda row: order.get(row[0].Name, 0))
            return found
        errors._fw_lostbind = getattr(whatswrong.errors, "_fw_lostbind", False)
        errors._fw_lostpicks = True
        whatswrong.errors = errors
    if not getattr(rebuilderrors.tooltip, "_fw_lostpicks", False):
        def tooltip(obj, _old=rebuilderrors.tooltip):
            words = text(obj) if obj is not None else ""
            if words:
                return "Rebuild error: " + words
            said, words = _old(obj), short(obj)
            return said or ("Warning: " + words if words else said)
        tooltip._fw_lostbind = getattr(rebuilderrors.tooltip, "_fw_lostbind", False)
        tooltip._fw_lostpicks = True
        rebuilderrors.tooltip = tooltip
    if not getattr(fmtree._warned, "_fw_lostpicks", False):
        def warned(obj, _old=fmtree._warned):
            return _old(obj) or bool(short(obj))
        warned._fw_dangling = getattr(fmtree._warned, "_fw_dangling", False)
        warned._fw_lostpicks = True
        fmtree._warned = warned
    if not getattr(whatswrong.warnings, "_fw_lostpicks", False):
        def warnings(doc, _old=whatswrong.warnings):
            found = list(_old(doc))
            more = [(o, short(o)) for o in doc.Objects if short(o)]
            if more:
                order = {o.Name: i for i, o in enumerate(doc.Objects)}
                found = sorted(found + more, key=lambda row: order.get(row[0].Name, 0))
            return found
        warnings._fw_dangling = getattr(whatswrong.warnings, "_fw_dangling", False)
        warnings._fw_lostpicks = True
        whatswrong.warnings = warnings


def install(gui=True):
    if _obs[0] is not None:
        return
    _obs[0] = _Observer()
    App.addDocumentObserver(_obs[0])
    if gui:
        import FreeCADGui as Gui
        _obs.append(_EditWatch())
        Gui.addDocumentObserver(_obs[-1])
        _patch()
