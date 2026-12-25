# SPDX-License-Identifier: LGPL-2.1-or-later
"""A solid made outside Part Design (a Part Box, an imported STEP) counts as the part's body.

SolidWorks has one kind of solid body: every feature works on an imported or primitive
solid as on an extruded one. FreeCAD's Part Design features need a PartDesign Body, so a
part with no Body and one loose solid gets one on the first feature, with the solid as its
base feature (FreeCAD's own Body-from-solid; Undo takes it back)."""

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

try:
    import FreeCADGui as Gui
except ImportError:
    Gui = None

_SKIP = ("PartDesign::", "App::", "Sketcher::", "Spreadsheet::", "TechDraw::", "Part::Datum")


def _solid(o):
    try:
        return not o.Shape.isNull() and bool(o.Shape.Solids)
    except Exception:
        return False


_GEN = [0]            # bumped by any document change (an object changed, added, removed, a rebuild)
_CACHE = {}           # document name -> (_GEN, its loose solids)


class _Changes:
    def _bump(self, *args):
        _GEN[0] += 1
    slotChangedObject = slotCreatedObject = slotDeletedObject = slotRecomputedDocument = _bump
    slotDeletedDocument = slotUndoDocument = slotRedoDocument = _bump


_OBSERVER = []


def loose_solids(doc):
    """Top-level shown solids not used by another feature, in a part with no PartDesign Body.

    Many Features commands ask this from IsActive, which FreeCAD polls several times a second: the
    answer is kept until something in a document changes (on 144 loose parts it cost 9 ms a call)."""
    if doc is None:
        return []
    if not _OBSERVER:
        try:
            _OBSERVER.append(_Changes())
            App.addDocumentObserver(_OBSERVER[0])
        except Exception:
            pass
    kept = _CACHE.get(doc.Name) if _OBSERVER else None
    if kept is not None and kept[0] == _GEN[0] and all(_alive(o) for o in kept[1]):
        return list(kept[1])
    out = _loose_solids(doc)
    _CACHE[doc.Name] = (_GEN[0], list(out))
    return out


def _alive(o):
    try:
        return o.Document is not None and o.isValid()
    except Exception:
        return False


def _in_cam_job(o):
    """o belongs to a CAM Job (its Model group's copy of the part, its Stock): the Job keeps those
    as solids of its own, so with a Job in the file Split and Intersect found no single part (Add-Ins
    sweep, 11-19)."""
    def job(u):
        return u.TypeId.startswith(("Path::", "CAM::")) or type(getattr(u, "Proxy", None)).__name__ == "ObjectJob"
    try:
        for u in o.InList:
            # linked by the Job itself (Stock), or in one of its groups (Model): not a solid that merely
            # feeds a member of the Job (the design part the Job's model copies)
            if job(u) or (u.TypeId.startswith("App::DocumentObjectGroup") and any(job(g) for g in u.InList)):
                return True
    except Exception as _fw_err:
        _fw_log("solidbody.py:cam", _fw_err)
    return False


def _cam_part(u):
    """u is a CAM Job or one of its members (the model clone, the stock): using a solid does not make it
    a step of another feature."""
    proxy = getattr(u, "Proxy", None)
    return u.TypeId.startswith(("Path::", "CAM::")) or type(proxy).__name__ == "ObjectJob" or _in_cam_job(u)


def _cam_tool(o):
    """A Body a CAM Job keeps for a tool bit's shape: not a body of the design."""
    try:
        return any(_cam_part(u) for u in o.InListRecursive)
    except Exception:
        return False


def _loose_solids(doc):
    if any(o.TypeId == "PartDesign::Body" and not _cam_tool(o) for o in doc.Objects):
        return []
    out = []
    for o in doc.Objects:
        if o.TypeId.startswith(_SKIP) and not is_repeat(o) or not hasattr(o, "Shape") or not _solid(o):
            continue
        if used(o):
            continue                                  # the input of a boolean or a body already
        if _in_cam_job(o):
            continue                                  # a CAM Job's model copy or stock: no part of the design
        try:
            if not shown(o):
                continue
        except Exception as _fw_err:
            _fw_log("solidbody.py:52", _fw_err)
        out.append(o)
    return out


def used(o):
    """Another feature goes on with o. A folder, a part group, a file read as a link group and a CAM Job only hold it, a
    drawing shows it: its views follow to the body (drawviews.follow_imported_bodies). A plane, a curve or a surface
    made on it only points at it: SolidWorks goes on with the solid then, too."""
    return any(not _holds(u) and not points_at(u, o) for u in o.InList)


def _holds(u):
    return u.TypeId.startswith(("App::DocumentObjectGroup", "App::Part", "App::LinkGroup", "TechDraw::")) \
        or _cam_part(u) or is_repeat(u)


def points_at(u, o):
    """u only refers to faces, edges or points of o. A feature that makes a solid of them uses o up."""
    if _is_reference(u):
        return True
    try:
        if u.Shape.isNull() or u.Shape.Solids:
            return False
        links = [getattr(u, name) for name in u.PropertiesList if "Link" in u.getTypeIdOfProperty(name)]
        found = [one for link in links for one in (link if isinstance(link, list) else [link])
                 if one is o or isinstance(one, tuple) and one[0] is o]
        return bool(found) and all(isinstance(one, tuple) and any(one[1]) for one in found)
    except Exception:
        return False


def _is_reference(o):
    """A plane, an axis, a point, a coordinate system or a sketch, or the hidden copy of a pick that one hangs on."""
    from . import datumkeep
    return o.TypeId in datumkeep.KINDS or o.TypeId == "Sketcher::SketchObject" or bool(getattr(o, "FwDatumRef", ""))


def stands_on(o):
    """The one solid that a plane, an axis, a point or a sketch beside the bodies is made on, else None."""
    found = _stands_on([o]) if _is_reference(o) and o.getParentGeoFeatureGroup() is None else ()
    return found[0] if len(found) == 1 else None


def _stands_on(refs):
    """The solids that these planes, axes, points and sketches refer to, also through one another."""
    from . import weattach
    refs, found = list(refs), []
    for o in refs:                      # grows
        copied = getattr(o, "FwDatumRef", "")       # a hidden copy of a pick: of this object
        for below in [o.Document.getObject(copied)] if copied else o.OutList:
            below = weattach.source(below)
            if below is None or below in refs or below in found:
                continue
            if _is_reference(below):
                refs.append(below)
            elif (is_repeat(below) or not below.TypeId.startswith(_SKIP)) and hasattr(below, "Shape") and _solid(below):
                found.append(below)
    return found


def is_repeat(o):
    """A solid that a file holds several times is read once; the others are links to it in the file's link group."""
    if o.TypeId != "App::Link" or not _link_groups(o):
        return False
    source = o.LinkedObject
    return source is not None and source.TypeId == "Part::Feature" and source.Document is o.Document


_REPEAT = {}            # (document, solid) names -> the repeat that the solid was made from


def _copy_of(link):
    """A repeat as a solid of its own: a body needs one as its base."""
    group = _link_groups(link)[0]
    copy = link.Document.addObject("Part::Feature", "Imported")
    copy.Label = link.Label
    copy.Shape = link.Shape
    copy.Placement = _place_of(link).multiply(link.Placement)
    if link.LinkedObject.ViewObject is not None:
        copy.ViewObject.ShapeAppearance = link.LinkedObject.ViewObject.ShapeAppearance
    group.setElementVisible(link.Name, False)
    _REPEAT[link.Document.Name, copy.Name] = link
    return copy


def picked_on(body):
    """The solid in the view that body was made from: its base feature, or the repeat that one is a copy of."""
    base = body.BaseFeature
    link = _REPEAT.get((body.Document.Name, base.Name)) if base is not None else None
    return link if link is not None and _alive(link) and link in body.Document.Objects else base


def shown(o):
    """o is seen in the view. A link group shows what it holds by eyes of its own, whatever the solid's own eye says."""
    groups = _link_groups(o)
    if not groups:
        return o.ViewObject.Visibility
    return all(g.isElementVisible(o.Name) != 0 and shown(g) for g in groups)


def _link_groups(o):
    return [g for g in o.InList if g.TypeId == "App::LinkGroup"]


def groups_of(o):
    """The link groups around o, the outermost first."""
    groups = _link_groups(o)
    return groups_of(groups[0]) + groups[:1] if groups else []


def _place_of(o):
    """Where the link groups around o put it."""
    groups = _link_groups(o)
    return _place_of(groups[0]).multiply(groups[0].Placement) if groups else App.Placement()


def loose_solid(doc):
    """The solid a feature would go on: the picked one, or the only one."""
    found = loose_solids(doc)
    if Gui is not None:
        try:
            picked = [s.Object for s in Gui.Selection.getSelectionEx(doc.Name)]
            for o in picked + ([stands_on(o) for o in picked] if len(found) > 1 else []):
                if o in found:
                    return o
        except Exception as _fw_err:
            _fw_log("solidbody.py:67", _fw_err)
    return found[0] if len(found) == 1 else None


def hand_over(body, solid):
    """The body shows the solid from now on, in the solid's colours. A solid that stayed visible covered every cut."""
    if Gui is None or getattr(solid, "ViewObject", None) is None:
        return
    from . import appearance
    appearance.take_over(body, solid)
    groups = _link_groups(solid)
    if groups:                  # a file read as a link group: the group moves the solid and has its own eye for it
        body.Placement = _place_of(solid)
        groups[0].setElementVisible(solid.Name, False)
    else:
        solid.ViewObject.Visibility = False


def adopt(doc, solid=None, body=None, step=True):
    """A PartDesign Body (body: an empty one that is there) with solid as its base feature, made the active body. None
    if nothing fits. An undo step of its own, or with step=False a part of the one that the caller has open."""
    solid = solid or loose_solid(doc)
    if solid is None:
        return None
    if step:
        doc.openTransaction("Body")
    repeat = solid if is_repeat(solid) else None
    try:
        if repeat is not None:
            solid = _copy_of(repeat)
        body = body or doc.addObject("PartDesign::Body", "Body")
        try:
            for group in solid.InList:      # before it gets the solid: FreeCAD puts the base where the solid is seen
                if group.TypeId == "App::Part":
                    group.addObject(body)
                    break
        except Exception as _fw_err:
            _fw_log("solidbody.py:86", _fw_err)
        body.BaseFeature = solid
        doc.recompute()
        hand_over(body, solid)
        bring_along(body, repeat or solid)
    finally:
        if step:
            doc.commitTransaction()
    if Gui is not None:
        try:
            Gui.ActiveDocument.ActiveView.setActiveObject("pdbody", body)
        except Exception as _fw_err:
            _fw_log("solidbody.py:94", _fw_err)
    return body


def _loose_references(body, solid):
    """The planes, axes, points and sketches beside the bodies that go into the new body with the solid: FreeCAD puts no
    sketch on a plane outside the body. Every plane, axis and point goes, a sketch when it hangs on the solid or on
    one of them, or is picked. What a feature of FreeCAD's Part workbench goes on with stays, with all that hangs on it,
    and so does what is made on another solid."""
    doc = body.Document
    if any(o.TypeId.startswith("Assembly::") for o in doc.Objects):
        return []
    home = body.getParentGeoFeatureGroup()
    loose = [o for o in doc.Objects if _is_reference(o) and o.getParentGeoFeatureGroup() in (None, home)]
    picked = [s.Object for s in Gui.Selection.getSelectionEx(doc.Name)] if Gui is not None else []
    out, seen = [], []
    for first in loose:
        if first in seen:
            continue
        together, stays, goes = [first], False, False
        for o in together:                  # grows: all that hangs together
            goes = goes or o.TypeId != "Sketcher::SketchObject" or solid in o.OutList or o in picked
            for other in o.InList + o.OutList:
                if other in loose:
                    if other not in together:
                        together.append(other)
                elif other in o.InList and not _holds(other) and not other.TypeId.endswith("Python"):
                    stays = True
        seen += together
        below = _stands_on(together)        # made on another solid of the file: they wait for that one
        if goes and not stays and (solid in below or not below or any(o in picked for o in together)):
            out += together
    return [o for o in doc.Objects if o in out]


# FreeCAD's Part workbench has its own kinds of reference geometry. Inside a body the pages know Part Design's.
_IN_A_BODY = {"Part::DatumPlane": "PartDesign::Plane", "Part::DatumLine": "PartDesign::Line",
              "Part::DatumPoint": "PartDesign::Point", "Part::LocalCoordinateSystem": "PartDesign::CoordinateSystem"}
_ALONG = {}             # (document, body) names -> [(as it was, as it is in the body)]


def came_along(body):
    """Names of the planes, axes, points and sketches that went into the body in the step that made it."""
    return {new.Name for _old, new in _ALONG.get((body.Document.Name, body.Name), ()) if _alive(new)}


def _links(o):
    """{property: value} of o's links that can be written again."""
    return {name: getattr(o, name) for name in o.PropertiesList
            if o.getTypeIdOfProperty(name).startswith(("App::PropertyLink", "App::PropertyXLink"))
            and name not in ("ExternalGeometry", "ExternalGeo", "OriginFeatures", "Group", "_Body")
            and "ReadOnly" not in o.getEditorMode(name) and getattr(o, name)}


def _body_datum(o, body):
    """The Part workbench's plane, axis, point or coordinate system o as Part Design's own kind, new in body, with all
    that it keeps (its references, values and equations)."""
    new = body.newObject(_IN_A_BODY[o.TypeId], o.Name)
    label = o.Label if o.Label != o.Name else ""        # one without a name of its own is called as one made here
    for name in o.PropertiesList:
        kind = o.getTypeIdOfProperty(name)
        if name in ("Label", "ExpressionEngine", "Visibility", "Shape", "OriginFeatures", "Role"):
            continue
        try:
            if name not in new.PropertiesList:
                new.addProperty(kind, name, o.getGroupOfProperty(name), o.getDocumentationOfProperty(name))
                new.setPropertyStatus(name, o.getPropertyStatus(name))
            elif new.getTypeIdOfProperty(name) != kind or "ReadOnly" in new.getEditorMode(name) and name != "Placement":
                continue
            setattr(new, name, getattr(o, name))
        except Exception as _fw_err:
            _fw_log("solidbody.py:_body_datum " + name, _fw_err)
    for path, text in o.ExpressionEngine:
        new.setExpression(path, text)
    if label:
        o.Label = label + " "       # two objects cannot have one name in the tree
        new.Label = label
    if new.ViewObject is not None:
        new.ViewObject.Visibility = o.ViewObject.Visibility
    return new


def _stands(o, place):
    """Whether o is still where it was: a plane may lie differently in itself, an axis along itself, a point may turn."""
    from . import datumkeep
    now = o.getGlobalPlacement()
    kind = datumkeep.KINDS.get(o.TypeId)
    z = App.Vector(0, 0, 1)
    along, before = now.Rotation.multVec(z), place.Rotation.multVec(z)
    gap = now.Base - place.Base
    if kind == "plane":
        return (along - before).Length < 1e-7 and abs(gap.dot(before)) < 1e-6
    if kind == "axis":
        return (along - before).Length < 1e-7 and gap.cross(before).Length < 1e-6
    return gap.Length < 1e-6 if kind == "point" else now.isSame(place, 1e-6)


def _put_back(doc, goals):
    """goals: [(plane, axis, point or sketch, its global place before)]. In a body whose solid is in a moved group a plane
    is the same one but lies turned in itself: a sketch on it gets the difference as its offset."""
    waits = [(o, place) for o, place in goals if not _stands(o, place) or not o.getGlobalPlacement().isSame(place, 1e-6)]
    moved = []
    while waits:
        held = [o for o, _place in waits]
        o, place = next((w for w in waits if not any(up in held for up in w[0].OutListRecursive)), waits[0])
        waits.remove((o, place))
        if any(up in moved for up in o.OutListRecursive):
            moved.append(o)                 # what it stands on moved: it goes with it
        elif not _stands(o, place):
            if getattr(o, "MapMode", "Deactivated") != "Deactivated":
                o.AttachmentOffset = o.AttachmentOffset.multiply(o.getGlobalPlacement().inverse().multiply(place))
                doc.recompute()
            if not _stands(o, place):
                moved.append(o)
    for o in moved:
        App.Console.PrintWarning("FreeCAD: %s is at another place now. Edit it and pick its references again.\n" % o.Label)


def bring_along(body, solid):
    """The reference geometry made on an imported solid goes on in its body, at the same place."""
    for key in [k for k in _ALONG if k[0] not in App.listDocuments()]:
        del _ALONG[key]
    _ALONG.pop((body.Document.Name, body.Name), None)
    try:
        found = _loose_references(body, solid)
        if not found:
            return
        import re
        from . import refplane
        doc = body.Document
        base = next(o for o in body.Group if o.TypeId == "PartDesign::FeatureBase")
        places = [o.getGlobalPlacement() for o in found]
        picked = [(e.Object, tuple(e.SubElementNames) or ("",), list(e.PickedPoints))
                  for e in Gui.Selection.getSelectionEx(doc.Name)] if Gui is not None else []
        now = {}                                        # as it was -> as it is in the body
        for o in found:
            if getattr(o, "FwDatumRef", ""):
                if o.FwDatumRef == solid.Name:
                    now[o] = base                       # the hidden copy of the solid for a plane beside it
                continue
            home = o.getParentGeoFeatureGroup()
            if home is not None:
                home.removeObject(o)
            if o.TypeId in _IN_A_BODY:
                now[o] = _body_datum(o, body)
            else:
                body.addObject(o)
                now[o] = o

        def moved(pick):
            """A pick as a feature in the body knows it: an object, or (object, elements)."""
            o, subs = pick if isinstance(pick, tuple) else (pick, None)
            new = base if o is solid else now.get(o)
            if new is None and subs is not None and o is not None and o.getParentGeoFeatureGroup() is not body:
                near = [refplane.datum_ref(o, sub, body) for sub in (subs if isinstance(subs, (list, tuple)) else [subs]) or [""]]
                return near[0][0], tuple(sub for _o, sub in near)
            new = o if new is None else new
            return new if subs is None else (new, subs)

        for o, new in now.items():
            if new is base:
                continue
            for name, value in _links(new).items():
                then = [moved(one) for one in value] if isinstance(value, list) else moved(value)
                if then != value:
                    setattr(new, name, then)
            for user in o.InList if new is not o else ():       # what beside the body goes on with it: a surface, a curve
                if user in now or _holds(user):
                    continue
                for name, value in _links(user).items():
                    swap = lambda one: (now[one[0]], one[1]) if isinstance(one, tuple) and one[0] is o else new if one is o else one
                    then = [swap(one) for one in value] if isinstance(value, list) else swap(value)
                    if then != value:
                        setattr(user, name, then)
                for path, text in user.ExpressionEngine:
                    then = re.sub(r"(?<![\w.])%s\." % re.escape(o.Name), new.Name + ".", text)
                    if then != text:
                        user.setExpression(path, then)
        for o, new in list(now.items()):
            if new is not base and getattr(new, "MapMode", "Deactivated") == "Deactivated":
                new.Placement = body.getGlobalPlacement().inverse().multiply(places[found.index(o)])
        along = _ALONG[doc.Name, body.Name] = [(o, new) for o, new in now.items() if new is not base]
        gone = [o for o, new in along if new is not o]
        goals = [(new, places[found.index(o)]) for o, new in along]
        if any(o in now for o, _subs, _points in picked):
            Gui.Selection.clearSelection()
        else:
            picked = []
        for o in gone:
            for name, value in _links(o).items():       # nothing is held by one that goes
                setattr(o, name, [] if isinstance(value, list) else None)
            doc.removeObject(o.Name)
        refplane.tidy(doc, None)
        doc.recompute()
        _put_back(doc, goals)
        for o, subs, points in picked:
            new = next((n for old, n in along if old is o), None)
            for i, sub in enumerate(subs):
                point = tuple(points[i]) if i < len(points) else ()
                if new is None:
                    Gui.Selection.addSelection(doc.Name, o.Name, sub, *point)
                else:
                    Gui.Selection.addSelection(doc.Name, body.Name, "%s.%s" % (new.Name, sub), *point)
    except Exception as _fw_err:
        App.Console.PrintWarning("FreeCAD: reference geometry beside the import: %s\n" % _fw_err)


def picks_on(body, picks):
    """The picks {field: [(object, element)]} of a feature on body: those on a repeat are on the solid made from it, those
    on a plane or an axis that went into the body are on the one there."""
    if not picks or body is None:
        return picks
    now = [(old, new) for old, new in _ALONG.get((body.Document.Name, body.Name), ()) if old is not new]
    link = picked_on(body)
    if link is not None and link is not body.BaseFeature:
        now.append((link, body.BaseFeature))
    if not now:
        return picks

    def one(pick):
        if isinstance(pick, tuple):
            return (one(pick[0]),) + pick[1:]
        return next((new for old, new in now if pick is old), pick)
    return {name: [one(p) for p in value] if isinstance(value, (list, tuple)) else one(value)
            for name, value in picks.items()}


def move_picks(body, solid=None):
    """What was picked on the imported solid is picked on the part made from it: a page looks for its picks there."""
    try:
        solid = solid or picked_on(body)
        base = next(o for o in body.Group if o.TypeId == "PartDesign::FeatureBase")
        doc = body.Document
        found = Gui.Selection.getSelectionEx(doc.Name)
        inside = {solid: base}
        inside.update((o, o) for o in body.Group)       # a plane or a sketch that went into the body with it
        if not any(entry.Object in inside for entry in found):
            return
        Gui.Selection.clearSelection()
        for entry in found:
            now = inside.get(entry.Object)
            holder, path = (body, now.Name + ".") if now is not None else (entry.Object, "")
            points = list(entry.PickedPoints)
            for i, sub in enumerate(entry.SubElementNames or ("",)):
                point = tuple(points[i]) if i < len(points) else ()
                Gui.Selection.addSelection(doc.Name, holder.Name, path + sub, *point)
    except Exception as _fw_err:
        _fw_log("solidbody.py:move_picks", _fw_err)


def whole_part(doc):
    """The imported or primitive solid that is all there is of the part, for a page that makes the part's body of it
    (open_page). None with several solids and in a weldment: their pages take whole bodies."""
    if doc is not App.ActiveDocument:
        return None                 # a part edited in the assembly
    found = loose_solids(doc)
    if len(found) != 1 or found[0].TypeId.endswith("Python") or len(found[0].Shape.Solids) != 1:
        return None
    return found[0]


def open_page(doc, solid, panel, title):
    """The page panel on a new body around solid. The body is made in the page's own step: Cancel takes it out, and so
    does one Undo after OK."""
    from . import mirrorpm
    if doc not in App.listDocuments().values() or not _alive(solid) or Gui.Control.activeDialog():
        return
    doc.openTransaction(title)
    step = App.getActiveTransaction()
    try:
        body = adopt(doc, solid, step=False)
        move_picks(body)
        page = panel(doc, body, mirrorpm.preselected(doc), step)
    except Exception:
        doc.abortTransaction()
        show_again(solid)
        raise
    Gui.Control.showDialog(page)


def show_again(solid):
    """After Cancel on the page that made the body around solid: what is shown does not come back by itself."""
    try:
        if solid is not None and solid.ViewObject is not None and not solid.ViewObject.Visibility \
                and not used(solid):        # (set again, a group hides it)
            solid.ViewObject.Visibility = True
    except ReferenceError:
        pass                                # the copy of a repeated solid went too


def tip_or_base(body):
    """The body's tip, or its base feature when no feature was added yet."""
    tip = getattr(body, "Tip", None)
    return tip if tip is not None else getattr(body, "BaseFeature", None)
