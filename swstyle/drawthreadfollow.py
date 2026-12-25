# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: cosmetic thread lines in drawing views follow their threads.

Model Items' Cosmetic threads (and Document Properties' auto insert of them) draw each thread as cosmetic lines
in the view: the thin circle end on, the two thread lines and the end line from the side. They were drawn once:
a thread made longer, moved to another hole, resized (M8 to M10), turned internal, or deleted left its old lines
on the sheet, and a view turned to another direction kept lines for the old one. SolidWorks' thread display is
the model's, so it always shows the thread as it is.

On, the lines remember which thread they show (per view, the hidden property SWThreadLineLinks: the thread, its
ThreadInfo and the view's direction when they were drawn). Whenever a document recomputes, each view's thread
lines whose thread changed (ThreadInfo) or whose view turned are taken off and drawn again the same way
(drawannot.cosmetic_threads, so section views keep drwsectthreads' rules); the lines of a deleted thread, or of
one that no longer has a thread, are taken off. A thread a hole or a pattern carries itself can be gone for a while
(the instance skipped, the feature suppressed, rolled back or failed): the view remembers it without lines, and draws
it when it is back. Lines drawn before this (no link) are left as they are.

On by default. Switch: Preferences parameter "CosmeticThreadFollow" (Mod/FreeWorks/Drawings)
= True, read live (off: lines are drawn as before, without links, and nothing follows). install() (drawannot
calls it when it loads) wraps drawannot.cosmetic_threads (Model Items and auto insert both call it through the
module) and adds a document observer.
"""

import json
from contextlib import contextmanager

import FreeCAD as App
from PySide import QtCore

from . import cosmeticsafe
from . import drawmodeldocs
from . import drawviews
from . import holethreads
from . import restorehook

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "CosmeticThreadFollow"
LINKS = "SWThreadLineLinks"
LINES = "SWThreadLines"
_DRAWN = {}         # {(document, view): its thread lines' tags when it was last painted with them}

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


def view_sig(view):
    """What the drawn lines depend on in the view itself: its direction and X direction."""
    out = []
    for name in ("Direction", "XDirection"):
        v = getattr(view, name, None)
        out.append([round(v.x, 6), round(v.y, 6), round(v.z, 6)] if v is not None else None)
    return out


def stands(view, places):
    """How the thread's body is turned at each place the view shows it, and in an assembly where it is. (Moving a part
    moves the whole view.)"""
    from . import asmdrawing
    base = asmdrawing.assembly_of_view(view) is not None
    return [[round(q, 6) for q in (*at.Rotation.Q, *(at.Base if base else ()))] for at in places]


def _same_places(was, now):
    """was: from the view, without the positions when it was drawn before they were kept."""
    return len(was) == len(now) and all(abs(p - q) < 1e-4 for a, b in zip(was, now) for p, q in zip(a, b))


def links(view):
    try:
        return json.loads(getattr(view, LINKS, "") or "[]")
    except ValueError:
        return []


def set_links(view, items):
    if LINKS not in view.PropertiesList:
        view.addProperty("App::PropertyString", LINKS, "FreeCAD", "cosmetic thread lines: the thread each shows")
        try:
            view.setPropertyStatus(LINKS, "Hidden")
        except Exception as error:
            _fw_log("drawthreadfollow hide", error)
    setattr(view, LINKS, json.dumps(items))


def take_off(view, tags):
    """The lines off the view (and out of its SWThreadLines list)."""
    tags = [t for t in tags if t]
    cosmeticsafe.drop_edges(view, tags)
    if LINES in view.PropertiesList:
        setattr(view, LINES, [t for t in getattr(view, LINES) if t not in tags])


@contextmanager
def in_one_go(DA, views):
    """Many lines at once. FreeCAD paints the whole view again for every line added to one that shows: 17 s for the
    threads of 100 holes. Out of sight nothing is painted, and at the end each view is painted once. The middle of the
    view stays where it is meanwhile, so it is worked out once too."""
    hidden = []
    try:
        for view in views:
            look = view.ViewObject
            if look is not None and look.Visibility:
                look.Visibility = False
                hidden.append(view)
            DA.MIDDLES[view] = DA._shown_centre(view)
        yield
    finally:
        for view in views:
            DA.MIDDLES.pop(view, None)
        for view in hidden:
            view.ViewObject.Visibility = True
            view.requestPaint()
        for view in views:
            _DRAWN[(view.Document.Name, view.Name)] = lines_of(view)


def lines_of(view):
    return tuple(getattr(view, LINES, ()))


def paint_again(doc):
    """After Undo and Redo: each view whose thread lines went or came back, painted with the lines it has now. FreeCAD
    left the old ones on the sheet until the next rebuild, and every line of a view shown again by an Undo too thin."""
    for key, lines in list(_DRAWN.items()):
        view = doc.getObject(key[1]) if key[0] == doc.Name else None
        if view is None or lines_of(view) == lines:
            continue
        _DRAWN[key] = lines_of(view)
        cosmeticsafe.refresh(view)
        view.requestPaint()


def linked_threads(DA, page, views, only, draw):
    """cosmetic_threads, thread by thread, each one's lines linked to it. draw: the original function."""
    made = []
    for view in views:
        mine = links(view)
        for o, at in DA.thread_places(view).items():
            info = o.ThreadInfo
            if only is not None and o not in only:
                continue
            got = draw(page, [view], only=[o]) or []
            tags = [t for v, ts in got if v is view for t in ts]
            if tags:
                key = "%s#%s" % (o.Document.Name, o.Name)
                mine = [it for it in mine if it.get("tags") or it.get("thread") != key]
                mine.append({"thread": key, "info": info, "view": view_sig(view),
                             "at": stands(view, at), "tags": tags})
            made += got
        if mine:
            set_links(view, mine)
    return made


def follow_view(DA, view, draw):
    """The view's linked thread lines brought up to date. True when something changed."""
    items = links(view)
    if not items or not drawviews.in_step(view):
        return False
    page = next((o for o in view.InList if o.TypeId == "TechDraw::DrawPage"), None)
    keep, redo, changed = [], [], False
    sig = view_sig(view)
    places = DA.thread_places(view)
    for it in items:
        model, o = drawmodeldocs.find(view.Document, it.get("thread"))
        if model is None or drawmodeldocs.in_part(model):       # the part is not open whole (or not its group): they stay
            keep.append(it)
            continue
        name = it["thread"].partition("#")[2]
        o = o or holethreads.find(model, name)              # a tap of an Advanced Hole, the thread of a copy
        info = getattr(o, "ThreadInfo", "") if o is not None else ""
        if not info:
            # what carries the thread itself ("LinearPattern:3,1/CosmeticThread") may show it again later
            waits = ":" in name and model.getObject(name.partition(":")[0]) is not None
            if it.get("tags") or not waits:
                take_off(view, it.get("tags", []))         # the thread is gone: so are its lines
                changed = True
            if waits:
                keep.append(dict(it, info="", tags=[]))
        elif places.get(o) == []:                       # its body is hidden in the view: it may be shown again later
            if it.get("tags"):
                take_off(view, it["tags"])
                changed = True
            keep.append(dict(it, at=[], tags=[]))
        elif info != it.get("info") or it.get("view") != sig or \
                ("at" in it and not _same_places(it["at"], stands(view, places.get(o, ())))):
            take_off(view, it.get("tags", []))
            redo.append(o)
            changed = True
        else:
            keep.append(it)
    if not changed:
        return False
    set_links(view, keep)
    if redo and page is not None:
        with in_one_go(DA, [view]):
            linked_threads(DA, page, [view], redo, draw)
    view.touch()
    return True


class _Observer:
    busy = False

    def __init__(self, DA, draw):
        self.DA, self.draw = DA, draw
        self.opening = {}       # {name of a document that is new or still opens: something was rebuilt since}

    def slotCreatedDocument(self, doc):
        if App.GuiUp:
            name = doc.Name
            self.opening[name] = False
            QtCore.QTimer.singleShot(50, lambda: self._is_new(name, doc))

    def _is_new(self, name, doc):
        """(restorehook knows by now whether doc is a file that opens, and calls opened() when it is open.)"""
        if App.listDocuments().get(name) is doc and not restorehook.opening(doc):
            self.opened(doc)

    def opened(self, doc):
        """The file is open. FreeCAD gave the lines in it other tags, and the links have these only now (drawmaint)."""
        if self.opening.pop(doc.Name, False):
            self.slotRecomputedDocument(doc)

    def slotRecomputedDocument(self, doc):
        if _Observer.busy or not enabled():
            return
        _Observer.busy = True
        from . import holethreads
        try:
            for d in list(App.listDocuments().values()):
                if d.Name in self.opening:
                    self.opening[d.Name] = True
                    continue
                hit = False
                for v in list(d.Objects):
                    if LINKS in getattr(v, "PropertiesList", ()):
                        try:
                            with holethreads.one_look():
                                hit = follow_view(self.DA, v, self.draw) or hit
                        except Exception as error:
                            _fw_log("drawthreadfollow follow", error)
                if hit:
                    d.recompute()
        except Exception as error:
            _fw_log("drawthreadfollow observer", error)
        finally:
            _Observer.busy = False

    def slotUndoDocument(self, doc):
        try:
            paint_again(doc)
        except Exception as error:
            _fw_log("drawthreadfollow undo", error)

    slotRedoDocument = slotUndoDocument

    def slotDeletedDocument(self, doc):
        self.opening.pop(doc.Name, None)
        for key in [k for k in _DRAWN if k[0] == doc.Name]:
            del _DRAWN[key]


_OBSERVER = []


def install(DA):
    if getattr(DA, "_fw_thread_follow", False):
        return
    draw0 = DA.cosmetic_threads

    def cosmetic_threads(page, views, only=None, _draw0=draw0):
        with in_one_go(DA, views):
            if not enabled():
                return _draw0(page, views, only)
            return linked_threads(DA, page, views, only, _draw0)
    DA.cosmetic_threads = cosmetic_threads
    DA._fw_thread_follow = True
    if not _OBSERVER:
        try:
            _OBSERVER.append(_Observer(DA, draw0))
            App.addDocumentObserver(_OBSERVER[0])
            restorehook.on_restored(_OBSERVER[0].opened, delay=1)       # after all that is done as the file opens
        except Exception as error:
            _fw_log("drawthreadfollow observer add", error)
