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
one that no longer has a thread, are taken off. Lines drawn before this (no link) are left as they are.

Off by default until the PC check passes: Preferences parameter "CosmeticThreadFollow" (Mod/FreeWorks/Drawings)
= True, read live (off: lines are drawn as before, without links, and nothing follows). install() (drawannot
calls it when it loads) wraps drawannot.cosmetic_threads (Model Items and auto insert both call it through the
module) and adds a document observer.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "CosmeticThreadFollow"
LINKS = "SWThreadLineLinks"
LINES = "SWThreadLines"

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


def view_sig(view):
    """What the drawn lines depend on in the view itself: its direction and X direction."""
    out = []
    for name in ("Direction", "XDirection"):
        v = getattr(view, name, None)
        out.append([round(v.x, 6), round(v.y, 6), round(v.z, 6)] if v is not None else None)
    return out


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


def thread_of(key):
    doc_name, _sep, name = str(key or "").partition("#")
    try:
        doc = App.getDocument(doc_name)
    except Exception:
        return None
    return doc.getObject(name) if doc is not None else None


def take_off(view, tags):
    """The lines off the view (and out of its SWThreadLines list)."""
    tags = [t for t in tags if t]
    for t in tags:
        try:
            view.removeCosmeticEdge(t)
        except Exception as error:
            _fw_log("drawthreadfollow remove", error)
    if LINES in view.PropertiesList:
        setattr(view, LINES, [t for t in getattr(view, LINES) if t not in tags])


def linked_threads(DA, page, views, only, draw):
    """cosmetic_threads, thread by thread, each one's lines linked to it. draw: the original function."""
    made = []
    for view in views:
        mine = links(view)
        for o in DA._model_objects(view):
            info = getattr(o, "ThreadInfo", "")
            if not info or (only is not None and o not in only):
                continue
            got = draw(page, [view], only=[o]) or []
            tags = [t for v, ts in got if v is view for t in ts]
            if tags:
                mine.append({"thread": "%s#%s" % (o.Document.Name, o.Name), "info": info, "view": view_sig(view),
                             "tags": tags})
            made += got
        if mine:
            set_links(view, mine)
    return made


def follow_view(DA, view, draw):
    """The view's linked thread lines brought up to date. True when something changed."""
    items = links(view)
    if not items:
        return False
    page = next((o for o in view.InList if o.TypeId == "TechDraw::DrawPage"), None)
    keep, redo, changed = [], [], False
    sig = view_sig(view)
    for it in items:
        o = thread_of(it.get("thread"))
        info = getattr(o, "ThreadInfo", "") if o is not None else ""
        if not info:
            take_off(view, it.get("tags", []))             # the thread is gone: so are its lines
            changed = True
        elif info != it.get("info") or it.get("view") != sig:
            take_off(view, it.get("tags", []))
            redo.append(o)
            changed = True
        else:
            keep.append(it)
    if not changed:
        return False
    set_links(view, keep)
    if redo and page is not None:
        linked_threads(DA, page, [view], redo, draw)
    view.touch()
    return True


class _Observer:
    busy = False

    def __init__(self, DA, draw):
        self.DA, self.draw = DA, draw

    def slotRecomputedDocument(self, doc):
        if _Observer.busy or not enabled():
            return
        _Observer.busy = True
        try:
            for d in list(App.listDocuments().values()):
                hit = False
                for v in list(d.Objects):
                    if LINKS in getattr(v, "PropertiesList", ()):
                        try:
                            hit = follow_view(self.DA, v, self.draw) or hit
                        except Exception as error:
                            _fw_log("drawthreadfollow follow", error)
                if hit:
                    d.recompute()
        except Exception as error:
            _fw_log("drawthreadfollow observer", error)
        finally:
            _Observer.busy = False


_OBSERVER = []


def install(DA):
    if getattr(DA, "_fw_thread_follow", False):
        return
    draw0 = DA.cosmetic_threads

    def cosmetic_threads(page, views, only=None, _draw0=draw0):
        if not enabled():
            return _draw0(page, views, only)
        return linked_threads(DA, page, views, only, _draw0)
    DA.cosmetic_threads = cosmetic_threads
    DA._fw_thread_follow = True
    if not _OBSERVER:
        try:
            _OBSERVER.append(_Observer(DA, draw0))
            App.addDocumentObserver(_OBSERVER[0])
        except Exception as error:
            _fw_log("drawthreadfollow observer add", error)
