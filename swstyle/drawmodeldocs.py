# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: which file a drawing's kept model keys mean after the files were closed and opened again.

A drawing keeps what a thread line, a thread callout, a weld symbol or a BOM row came from as "document#object", with
FreeCAD's name of the document. That name is the document's only while it stays open: a part started as "Unnamed" and
saved as Bracket.FCStd is "Unnamed" until it is closed and "Bracket" when it opens again. The key then named nothing
(or another new part), so the thread lines were taken off the sheet, a callout stopped following its thread, and a
BOM's dissolved subassemblies and typed cells came back as they were.

At each save the drawing notes the identity (Uid) and the file name of every document its keys name. When a document has
opened, each open drawing's keys are given the names those documents have now. A copy made with Save As has the Uid of
its original, so the file name decides between the two.

A drawing opened again also has its parts only in part: FreeCAD loads the objects the views show and leaves out the
rest, a cosmetic thread, a weld bead or a model note among them. Such a part says nothing about what it does not hold
(in_part), and Model Items loads it whole first (load_whole). FreeCAD does not save such a part either: whole() loads
it before the drawing changes something in it."""

import json
import os
import re

import FreeCAD as App

META = "FreeWorks:ModelDocs"            # in the drawing's Meta: {"document name": [Uid, file name without .FCStd]}
OWN = "/"                               # in place of the file name: the drawing itself (no file name has a slash)
KEY = re.compile(r"(?<![\w#])([^\W\d]\w*)#(?=[^\W\d])")
KINDS = ("App::PropertyString", "App::PropertyStringList")
NAMES = ("SWTablePart", "SWWeldDoc")    # these keep the document's name alone

_FW_SEEN = set()


def _fw_log(site, err):
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _stem(path):
    return os.path.splitext(os.path.basename(path or ""))[0]


def _rows(doc):
    try:
        got = json.loads(doc.Meta.get(META, "") or "{}")
        return got if isinstance(got, dict) else {}
    except ValueError:
        return {}


def _keep(doc, rows):
    meta = dict(doc.Meta)
    text = json.dumps(rows, sort_keys=True) if rows else ""
    if meta.get(META, "") == text:
        return
    if text:
        meta[META] = text
    else:
        meta.pop(META, None)
    doc.Meta = meta


def _kept(doc):
    """(object, property, value) of every FreeWorks text the drawing's objects keep."""
    for o in doc.Objects:
        for p in o.PropertiesList:
            if p.startswith("SW") and p != "SWText" and o.getTypeIdOfProperty(p) in KINDS:
                value = getattr(o, p)
                if value:
                    yield o, p, value


def in_part(doc):
    """True for a document FreeCAD loaded only in part, for another one that links to it."""
    return bool(getattr(doc, "Partial", False))


def lost(view):
    """True while the file of the part or assembly the view shows is missing: the view had lines when the drawing was
    saved (drawdocprops.store_pictures) and has no model now. What the drawing says about the model stays then."""
    from . import drawviews
    if drawviews.source_shapes(view):
        return False
    base = getattr(view, "BaseView", None)      # a section or a detail may name only the view it is made from
    return lost(base) if base is not None else bool(getattr(view, "SWLastPicture", ""))


def _is_drawing(doc):
    return bool(doc.findObjects("TechDraw::DrawPage"))


def _shown(doc):
    """The documents the drawing links to."""
    try:
        return [d for d in doc.getDependentDocuments() if d is not doc]
    except Exception as error:          # a link not resolved yet
        _fw_log("drawmodeldocs links", error)
        return []


def remember(doc):
    """Before the drawing is saved: the documents its keys name."""
    if not _is_drawing(doc):
        return
    names = set()
    for _o, p, value in _kept(doc):
        if p in NAMES:
            names.add(value)
            continue
        for text in ([value] if isinstance(value, str) else value):
            names.update(KEY.findall(text))
    old, docs, rows = _rows(doc), App.listDocuments(), {}
    for name in names:
        d = document(doc, name, old)
        if d is not None and d.Name == name:
            rows[name] = [d.Uid, OWN if d is doc else _stem(d.FileName)]
        elif name in old:
            rows[name] = old[name]      # its file is not open: as it was
        elif name in docs:
            rows[name] = [docs[name].Uid, _stem(docs[name].FileName)]
    _keep(doc, rows)


def document(doc, name, rows=None):
    """The open document that a key's "name" means in drawing doc, or None when its file is not open."""
    docs = App.listDocuments()
    here = docs.get(name)
    row = (_rows(doc) if rows is None else rows).get(name)
    if not row:
        return here
    uid, stem = row
    if stem == OWN:
        return doc
    if here is not None and here.Uid == uid and here is not doc:
        return here
    shown = _shown(doc)
    same = [d for d in docs.values() if d.Uid == uid and d is not doc]
    if same:
        return max(same, key=lambda d: (_stem(d.FileName) == stem, d in shown))
    return here if here in shown else None      # a key made since the last save, for a new document of that name


def find(doc, key):
    """(document, object) that "document#object" kept in drawing doc means; None for what is not there."""
    name, _sep, obj = str(key or "").partition("#")
    d = document(doc, name) if name else None
    return d, (d.getObject(obj) if d is not None and obj else None)


def rename(doc):
    """The drawing's keys with the names its documents have now. How many texts changed."""
    rows = _rows(doc)
    if not rows or not _is_drawing(doc):
        return 0
    now = {}
    for name in rows:
        d = document(doc, name, rows)
        if d is not None and d.Name != name:
            now[name] = d.Name
    if not now:
        return 0
    swap = lambda text: KEY.sub(lambda m: now.get(m.group(1), m.group(1)) + "#", text)
    n = 0
    for o, p, value in list(_kept(doc)):
        new = now.get(value, value) if p in NAMES else swap(value) if isinstance(value, str) else [swap(v) for v in value]
        if new != value:
            setattr(o, p, new)
            n += 1
    _keep(doc, {now.get(name, name): row for name, row in rows.items()})
    return n


def whole(doc, obj):
    """obj, something of a model that drawing doc shows, in its file loaded whole, before obj is changed: FreeCAD does
    not save a file it opened only in part, and says nothing, so the change would be gone. None when the file could not
    be loaded."""
    part = obj.Document
    if not in_part(part):
        return obj
    name, path = obj.Name, part.FileName
    load_whole(doc, [part])
    now = next((d for d in App.listDocuments().values() if d.FileName == path and not in_part(d)), None)
    return now.getObject(name) if now is not None else None


def load_whole(doc, parts=None):
    """The parts and assemblies drawing doc shows (or only parts) that are open only in part, loaded whole. Their
    windows open behind the drawing's. True when there was one."""
    import FreeCADGui as Gui
    from PySide import QtWidgets
    names = [d.Name for d in (_shown(doc) if parts is None else parts) if in_part(d) and d.FileName]
    if not names:
        return False
    mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
    front = mdi.activeSubWindow() if mdi is not None else None
    for name in names:
        try:
            Gui.reload(name)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s could not be loaded whole: %s\n" % (name, error))
    if front is not None:
        mdi.setActiveSubWindow(front)
    App.setActiveDocument(doc.Name)
    return True


def _opened(_doc):
    """A document has opened: it may be the one an open drawing's keys mean."""
    import FreeCADGui as Gui
    for doc in list(App.listDocuments().values()):
        try:
            gui = Gui.getDocument(doc.Name)
            was = gui.Modified
            if rename(doc):
                gui.Modified = was      # opening a drawing is not an edit
        except Exception as error:
            _fw_log("drawmodeldocs opened", error)


def install():
    from . import restorehook
    restorehook.on_restored(_opened)
