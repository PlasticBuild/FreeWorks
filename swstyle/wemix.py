# SPDX-License-Identifier: LGPL-2.1-or-later
"""Combine of a solid body of the part with structural members, end caps and gussets.

The solids of a Body and the bodies of a weldment are different objects: Combine took either of them, not both. Here the
Combine of the Body (multibody.Combine) also has the weldment's bodies in its property Members, by their references, as they
were before it. The body that comes out is a solid of the Body, and later features go on with it. The members that went
into it are used up: the Combine has a hidden follower among the weldment's features, as a cut has (webodycut), that takes
them out from there on. A trim or a cut that is made earlier in the tree still changes them, and the Combine with them.

The weldment makes its shapes again at every edit, so there is no link to them. follow() looks at them after each rebuild.
"""
import hashlib
import json
import re
import zlib

import FreeCAD as App
import FreeCADGui as Gui
import Part

from . import multibody, weldnext, weplace, weplates, werebuild, wetrim

MEMBERS, AT = "Members", "MembersAt"
GONE = "A structural member picked for this feature is gone. Edit the feature and pick the bodies again."


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def members(obj):
    """The references of the weldment's bodies in a Combine of the part."""
    return list(getattr(obj, MEMBERS, None) or [])


def _put(obj, refs):
    if MEMBERS not in obj.PropertiesList:
        if not refs:
            return
        obj.addProperty("App::PropertyStringList", MEMBERS, "Combine", "Bodies of the weldment")
        obj.addProperty("App::PropertyString", AT, "Combine", "How they were when this was made", 0, False, True)
        obj.setEditorMode(MEMBERS, 2)
    setattr(obj, MEMBERS, refs)


def _found(obj):
    """[shape or None] of its members before it, in the coordinates of its Body."""
    out = []
    back = weplace.place_of(obj).inverse()
    until = weldnext.later(obj)
    for ref in members(obj):
        body = weplates.tip(obj.Document, ref, until)
        out.append(None if body is None or body.Shape.isNull() else weplace.placed(
            body.Shape, back.multiply(weplace.place_of(obj.Document.getObject(body.Name)))))
    return out


def _print(shape):
    box = shape.BoundBox
    middles = [x for solid in shape.Solids for x in solid.CenterOfMass]
    return [round(x, 5) for x in (shape.Volume, shape.Area, *middles, box.XMin, box.YMin, box.ZMin, box.XMax,
                                  box.YMax, box.ZMax)]


def _at(shapes):
    return json.dumps([None if s is None else _print(s) for s in shapes])


def _named(ref, shape):
    """shape with names of its own for its faces, edges and corners. The weldment makes its objects again at every edit, and their
    numbers stand in the names: a Fillet on a member's edge after the Combine would lose it at each change of the frame."""
    seen, taken, names = {}, {}, {}

    def whole(name):
        def entry(found):
            number = int(found[1], 16)
            if number not in seen:
                known = shape.Hasher.getID(number)
                seen[number] = "{%s}" % (whole(known.Data) if known is not None else "")
            return seen[number]
        name = re.sub(r";:H-?[0-9a-f]*", ";:H", name)
        return re.sub(r"#([0-9a-f]+)", entry, name) if shape.Hasher else name
    for kind, parts in (("Face", shape.Faces), ("Edge", shape.Edges), ("Vertex", shape.Vertexes)):
        for number in range(1, len(parts) + 1):
            element = "%s%d" % (kind, number)
            name = whole(shape.getElementMappedName(element) or element)
            taken[kind, name] = again = taken.get((kind, name), 0) + 1
            names["WM%s" % hashlib.md5(("%s %s %s %d" % (ref, kind, name, again)).encode()).hexdigest()[:12]] = element
    shape = shape.copy()
    shape.ElementMap = {}
    shape.ElementMap = names
    shape.Tag = zlib.crc32(ref.encode()) & 0x3fffffff
    return shape


def shapes(obj):
    """What Combine builds with (multibody.Combine)."""
    if not members(obj):
        return []
    found = _found(obj)
    setattr(obj, AT, _at(found))
    if None in found:
        raise RuntimeError(GONE)
    return [solid for ref, shape in zip(members(obj), found) for solid in _named(ref, shape).Solids]


def takes(feature):
    """True for such a Combine: it needs a follower in the weldment."""
    return bool(members(feature))


def used(feature):
    """The references that it uses up: none while it is suppressed, rolled back or fails."""
    body = multibody.body_of(feature)
    if body is None or "Invalid" in feature.State or feature not in multibody._chain(body):
        return []
    return members(feature)


def looks(feature):
    """What webodycut's follower compares."""
    return [([App.Vector(zlib.crc32(ref.encode()) % 1000003, 0, 0) for ref in used(feature)], [])]


def follow(doc):
    """The part was rebuilt, and its weldment with it: a Combine whose members have changed is rebuilt too."""
    due = []
    for obj in doc.Objects:
        if takes(obj) and not getattr(obj, "Suppressed", False):
            try:
                found = _found(obj)
                if _at(found) != getattr(obj, AT, "") or "Invalid" in obj.State and None not in found:
                    due.append(obj)
            except Exception as err:
                _fw_log("wemix.py:follow", err)
    before = [used(obj) for obj in due]
    for obj in due:
        obj.touch()
    if due:
        werebuild.recompute(doc)
        if [used(obj) for obj in due] != before:        # it failed, or it works again: its members come back, or go
            from . import wemember
            wemember.refresh(doc)
    return bool(due)


# ---------------------------------------------------------------- the page
def page(obj, new):
    """The page of a body tool of the part: Combine takes the weldment's bodies too, where there are any."""
    from . import wecut
    mixed = obj.Proxy.Type == "SWStyle::Combine" and (members(obj) or wecut.all_refs(obj.Document))
    return (Page if mixed else multibody.BodyOpPanel)(obj, new)


def begin(obj, refs=()):
    """A new Combine starts with the members that are selected, when a solid is selected too. True when it has some."""
    from . import webodies
    if not refs:
        refs, _other = webodies._picked(obj.Document)
    if refs and obj.Bodies:
        _put(obj, list(refs))
    return bool(members(obj))


class Page(multibody.BodyOpPanel):
    """Bodies to Combine lists the solids first, then the weldment's bodies."""

    def _ref(self, picked, sub):
        for part in sub.split(".")[:-1]:
            picked = self.doc.getObject(part) or picked
        ref = weplates.ref_of(picked, sub)
        return ref if ref is not None and weplates.tip(self.doc, ref, weldnext.later(self.obj())) is not None else None

    def _fill(self):
        super()._fill()
        obj = self.obj()
        if obj is not None:
            from . import webodies
            for ref, shape in zip(members(obj), _found(obj)):
                self.list.addItem(webodies.name_of(self.doc, ref) if shape is not None else "(missing body)")

    def _ready(self):
        obj = self.obj()
        if obj is None:
            return False
        if obj.Operation == "Subtract":
            return bool(obj.MainBody) and (bool(members(obj)) or super()._ready())
        return bool(obj.Bodies) and len(obj.Bodies) + len(members(obj)) >= 2

    def _put(self, refs):
        _put(self.obj(), refs)
        self._rebuild()
        self._weldment()

    def _weldment(self):
        """The members that are used up go out of the view, the others come back."""
        werebuild.after_recompute(self.doc)
        if self.see_through.isChecked():
            self._set_see_through(True)

    def _set(self, prop, value):
        super()._set(prop, value)
        if members(self.obj()):
            self._weldment()

    def _remove_body(self, row):
        solids = len(self.obj().Bodies)
        if row < solids:
            super()._remove_body(row)
        else:
            refs = members(self.obj())
            if row - solids < len(refs):
                refs.pop(row - solids)
                self._put(refs)

    def _clear_bodies(self):
        if members(self.obj()):
            _put(self.obj(), [])
        super()._clear_bodies()
        self._weldment()

    def _clear(self):
        if self.target == "MainBody":
            super()._clear()
        else:
            self._clear_bodies()

    def _member_at(self, picked, pos):
        """The member under a click on the combined body."""
        obj = self.obj()
        if picked not in (obj, self.body) or pos is None:
            return None
        at = Part.Vertex(weplace.place_of(obj).inverse().multVec(App.Vector(*pos)))
        near = [(shape.distToShape(at)[0], ref) for ref, shape in zip(members(obj), _found(obj)) if shape is not None]
        solids = [s.distToShape(at)[0] for s in self._pieces()]
        return min(near)[1] if near and min(near)[0] < 1e-3 and not (solids and min(solids) < 1e-3) else None

    def _picked(self, obj_name, sub, pos=None):
        obj, picked = self.obj(), self.doc.getObject(obj_name)
        if obj is None or picked is None:
            return
        ref = self._ref(picked, sub) or self._member_at(picked, pos)
        if ref is None:
            super()._picked(obj_name, sub, pos)
            return
        from . import webodies
        if not obj.MainBody and webodies.switch(self, picked, sub):     # nothing picked yet: the page for members only
            return
        Gui.Selection.clearSelection()
        if self.target == "MainBody":
            self._say_error("The Main Body has to be a solid body of the part. To cut a structural member with a solid "
                            "body, use Cavity or an Extruded Cut.")
            return
        refs = members(obj)
        if ref in refs:
            refs.remove(ref)
        else:
            refs.append(ref)
        self._put(refs)

    def reject(self):
        from . import wemember
        done = super().reject()
        wemember.after_cancel(self.doc)
        return done


def switch(panel, picked, sub):
    """A click on a solid while the page for members is open: the page for both takes its place, with the same picks."""
    obj = panel.obj()
    if not panel.new or panel.kind != "SWStyle::Combine" or obj.Operation == "Subtract" and obj.MainBody:
        return False
    holder = panel._holder(picked, sub)
    if multibody.body_of(holder) is None or not sub:
        return False
    from PySide import QtCore
    doc, name, refs, operation = panel.doc, picked.Name, list(obj.Bodies), obj.Operation

    def again():
        if multibody.ACTIVE_PANEL[:1] != [panel]:
            return
        panel.reject()
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(doc.Name, name, sub)
        made = multibody.start_op("Combine", doc, [], members=refs)
        if made is not None and operation != made.Operation and multibody.ACTIVE_PANEL:
            multibody.ACTIVE_PANEL[0]._set_op(operation)
    QtCore.QTimer.singleShot(0, again)
    return True
