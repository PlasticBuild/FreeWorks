# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: Model Items' "Cosmetic thread callouts" puts each cosmetic thread's callout on the drawing.

Model Items (Annotations) gets a "Cosmetic thread callouts" row under "Cosmetic threads", as SolidWorks lists it.
On, each cosmetic thread of the model that a destination view sees (end on, or from the side) gets its callout
(the thread's own Thread callout text, e.g. "M10x1.5 - 6H" or "1/4-20 UNC - 2A", with the depth when it is
blind, in the drawing's length unit) as a note with a leader to the thread: end on, to the thread's circle at its upper right; from the side,
to the middle of the thread's outer line. The note is a FreeCAD note like any other (picked, it opens the Note
PM; it is attached to its view and moves with it). Eliminate duplicates (on) puts each thread's callout on the
sheet once, in the first view that sees it. A thread with "With thread callout" off has no callout to put.

Before this Model Items drew the cosmetic threads' lines only; their callouts never reached the drawing.

On by default. Switch: Preferences parameter "CosmeticThreadCallouts" (Mod/FreeWorks/Drawings)
= True, read when the Model Items PM opens (off: the row is not shown). install() (drawannot calls it when it
loads) wraps ModelItemsPanel's build and bring_in.

The note follows its thread, as SolidWorks' callout does: whenever a document recomputes, each such note whose
thread's callout text changed (size, standard, end condition, depth, class) takes the new callout (text typed
over the note is replaced then), and when the thread moved its leader goes to the new place (the note moves with
it). Turning "With thread callout" off on the thread, or deleting the thread, leaves the note as it was (delete
it in the drawing). install() also adds the document observer that does this (only while the parameter is on).
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "CosmeticThreadCallouts"
BOX = "SWModelItemsThreadCallouts"
OFFSET = 12.0          # mm on the sheet, up and right from the leader point to the note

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
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def leader_point(DA, view, info):
    """(3D point) where the callout's leader ends on the thread as view sees it, or None when the view sees the
    thread neither end on nor from the side."""
    from . import drawings as D
    V = App.Vector
    c = V(*info["centre"])
    ax = V(*info["direction"])
    R = float(info["radius"])
    L = float(info["length"])
    d, x, y = D.view_frame(view)
    if abs(abs(ax.dot(d)) - 1) < 1e-6:
        a = math.radians(45.0)
        return c + x * (R * math.cos(a)) + y * (R * math.sin(a))
    if abs(ax.dot(d)) < 1e-6:
        side = d.cross(ax)
        side.normalize()
        if side.dot(y) < 0 or (abs(side.dot(y)) < 1e-9 and side.dot(x) < 0):
            side = -side                     # the line nearer the top (or right) of the view
        return c + ax * (L / 2.0) + side * R
    return None


def thread_callouts(DA, page, views, eliminate_duplicates=True):
    """Model Items' Cosmetic thread callouts: a note with a leader for each cosmetic thread the views see."""
    import json
    from . import drawattach as AT
    V = App.Vector
    doc = page.Document
    seen = {getattr(o, "SWModelItemKey", "") for o in doc.Objects if hasattr(o, "SWModelItemKey")} \
        if eliminate_duplicates else set()
    made = []
    for view in views:
        for o, t in DA.shown_threads(view):
            text = shown_text(page.Document, o)
            info = o.ThreadInfo
            key = "threadcallout:%s#%s" % (o.Document.Name, o.Name)
            if not text or key in seen:
                continue
            try:
                p3 = leader_point(DA, view, t)
            except Exception as error:
                _fw_log("drawthreadcallout thread", error)
                continue
            if p3 is None:
                continue
            tip = DA.shown_sheet(view, p3)
            at = (tip[0] + OFFSET, tip[1] + OFFSET)
            fmt = {"align": "Left", "angle": 0.0, "size": DA.TEXT_SIZE, "border": "None"}
            body, reach = DA.note_svg(text, at, tip, "Filled arrow", doc=page.Document, **fmt)
            s = DA.svg_symbol(page, "Note", body, reach, at, "Note%d" % (1 + len(
                [n for n in doc.Objects if getattr(n, "SWAnnotation", "") == "Note"])), "Note")
            s.addProperty("App::PropertyString", "SWText", "FreeCAD", "note text")
            s.SWText = text
            s.addProperty("App::PropertyVector", "SWTip", "FreeCAD", "leader point")
            s.SWTip = V(tip[0], tip[1], 0)
            s.addProperty("App::PropertyString", "SWNoteFormat", "FreeCAD", "alignment, angle, height, border")
            s.SWNoteFormat = "%s|%g|%g|%s" % (fmt["align"], fmt["angle"], fmt["size"], fmt["border"])
            s.addProperty("App::PropertyString", "SWNoteOptions", "FreeCAD", "the Note PM's other options")
            s.SWNoteOptions = json.dumps(dict(fmt, arrow="Filled arrow"))
            s.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
            s.SWModelItemKey = key
            link(s, o, view, info)
            try:
                AT.attach(s, view)
            except Exception as error:
                _fw_log("drawthreadcallout attach", error)
            seen.add(key)
            made.append(s)
    return made


# --------------------------------------------------------------------------- the note follows its thread
LINK = "SWThreadCallout"            # "document#object" of the thread
LINK_VIEW = "SWThreadCalloutView"   # the view its leader is in
LINK_INFO = "SWThreadCalloutInfo"   # the thread's ThreadInfo when the leader was placed
LINK_TEXT = "SWThreadCalloutText"   # the thread's callout (in millimetres) when the note last took it
LINK_SHOWN = "SWThreadCalloutShown" # the text the note was given then, in the drawing's unit


def shown_text(doc, thread):
    """The thread's callout in the length unit of the drawing doc, with two decimals as its hole callouts have."""
    from . import drawannot, holethreads
    return holethreads.words(thread, drawannot._drawing_factor(doc), 2)


def link(note, thread, view, info):
    for name, doc in ((LINK, "the cosmetic thread this callout follows"), (LINK_VIEW, "the view of its leader"),
                      (LINK_INFO, "the thread's place when the leader was set"),
                      (LINK_TEXT, "the thread's callout the note last took")):
        _add(note, name, doc)
    setattr(note, LINK, "%s#%s" % (thread.Document.Name, thread.Name))
    setattr(note, LINK_VIEW, view.Name)
    setattr(note, LINK_INFO, info)
    _took(note, thread)


def _add(note, name, doc):
    if name not in note.PropertiesList:
        note.addProperty("App::PropertyString", name, "FreeCAD", doc)
        try:
            note.setPropertyStatus(name, "Hidden")
        except Exception as error:
            _fw_log("drawthreadcallout hide", error)


def _took(note, thread):
    """Remembers what the note shows of its thread now."""
    from . import holethreads
    _add(note, LINK_SHOWN, "the text the note last took")
    setattr(note, LINK_TEXT, holethreads.plain(thread))
    setattr(note, LINK_SHOWN, note.SWText)


def thread_of(note):
    from . import drawmodeldocs, holethreads
    key = str(getattr(note, LINK, "") or "")
    return holethreads.find(drawmodeldocs.find(note.Document, key)[0], key.partition("#")[2])


def follow(DA, note):
    """The note rewritten from its thread (its callout text, its leader at the thread). True when it changed."""
    thread = thread_of(note)
    if thread is None:
        return False
    from . import holethreads
    text = shown_text(note.Document, thread)
    info = getattr(thread, "ThreadInfo", "") or ""
    changed = False
    taken = getattr(note, LINK_TEXT, "")
    own = note.SWText == getattr(note, LINK_SHOWN, taken)       # no text typed over it
    if text and (holethreads.plain(thread) != taken or (own and text != note.SWText)):
        note.SWText = text                  # the thread changed: its new callout (text typed over it is replaced)
        _took(note, thread)                 # or only the drawing's unit did: typed text stays
        changed = True
    if info and info != getattr(note, LINK_INFO, ""):
        view = note.Document.getObject(getattr(note, LINK_VIEW, "") or "")
        shown = next(DA.shown_threads(view, [thread]), None) if view is not None else None
        p3 = leader_point(DA, view, shown[1]) if shown is not None else None
        if p3 is not None:
            tip = DA.shown_sheet(view, p3)
            dx, dy = tip[0] - note.SWTip.x, tip[1] - note.SWTip.y
            note.SWTip = App.Vector(tip[0], tip[1], 0)
            note.X, note.Y = float(note.X) + dx, float(note.Y) + dy
            changed = True
        setattr(note, LINK_INFO, info)
    if changed:
        DA.redraw_note(note)
    return changed


def follow_all(DA):
    """Every linked callout note of every open document brought up to date. The drawing documents changed."""
    out = []
    for doc in list(App.listDocuments().values()):
        for o in list(doc.Objects):
            if LINK not in getattr(o, "PropertiesList", ()):
                continue
            try:
                if follow(DA, o) and doc not in out:
                    out.append(doc)
            except Exception as error:
                _fw_log("drawthreadcallout follow", error)
    return out


class _Observer:
    """After any recompute: the linked callouts follow their threads (the drawings recomputed once more)."""
    busy = False

    def __init__(self, DA):
        self.DA = DA

    def slotRecomputedDocument(self, doc):
        if _Observer.busy or not enabled():
            return
        _Observer.busy = True
        try:
            for d in follow_all(self.DA):
                if d is not doc:
                    d.recompute()
        except Exception as error:
            _fw_log("drawthreadcallout observer", error)
        finally:
            _Observer.busy = False


_OBSERVER = []


# --------------------------------------------------------------------------- into Model Items
def install(DA):
    P = DA.ModelItemsPanel
    if getattr(P, "_fw_thread_callouts", False):
        return
    build0, bring0 = P.build, P.bring_in

    def build(self, _build0=build0):
        out = _build0(self)
        if enabled():
            try:
                from PySide import QtWidgets
                threads = self.ann_boxes["SWModelItemsThreads"]
                box = threads.parentWidget()
                lay = box.layout()
                b = QtWidgets.QCheckBox("Cosmetic thread callouts", box)
                b.setObjectName(BOX)
                lay.insertWidget(lay.indexOf(threads) + 1, b)
                self.ann_boxes[BOX] = b                 # Select all takes it too
            except Exception as error:
                _fw_log("drawthreadcallout row", error)
        return out

    def bring_in(self, views, components=None, _bring0=bring0):
        made = _bring0(self, views, components)
        b = getattr(self, "ann_boxes", {}).get(BOX)
        if b is not None and b.isChecked():
            try:
                from . import drawings as D
                targets = views or [v for v in D.views_of(self.page)
                                    if v.TypeId in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem")]
                notes = thread_callouts(DA, self.page, targets, self.dups.isChecked())
                if made is not None:
                    made += notes
                self.doc.recompute()
            except Exception as error:
                _fw_log("drawthreadcallout bring_in", error)
        return made
    P.build, P.bring_in = build, bring_in
    P._fw_thread_callouts = True
    if not _OBSERVER:
        try:
            _OBSERVER.append(_Observer(DA))
            App.addDocumentObserver(_OBSERVER[0])
        except Exception as error:
            _fw_log("drawthreadcallout observer add", error)
