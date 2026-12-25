# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks: sketch dimensions called W, H, T, min ... and their formulas.

FreeCAD reads W as watt, H as henry, T as tesla, min as minute. It takes a formula for a dimension of that name by its
number, also when the dimension gets the name later, and writes it into the file with the name. When the file is opened
again it cannot read that line: the formula is gone, the size stays, and nothing says so (one line in the Report view).

fits() tells whether a name can stand in a formula; the boxes that name or link a dimension ask it first. For files that
have such a formula already it is read from the file at opening, and its dimension gets a name FreeCAD can read (W_). Also
in a table, and when the dimension is in another file: that one opens with it, and its dimension gets the new name there."""

import contextlib
import os
import re
import zipfile
from xml.etree import ElementTree

import FreeCAD as App

_KNOWN = {}
_INSTALLED = []
SKETCH = "Sketcher::SketchObject"
# the owner of a dimension in a formula (a name, <<a label>>, or nothing: its own sketch), and the dimension's name
_REF = re.compile(r"(?:(?P<doc>[\w]+|<<(?:[^>\\]|\\.)*>>)#)?(?:(?P<owner>[^\W\d]\w*|<<(?:[^>\\]|\\.)*>>)\.|(?<![\w>)\]])\.?)"
                  r"Constraints\.(?P<name>[^\W\d]\w*)")


def fits(obj, name):
    """Whether FreeCAD can read a formula with the name in it. obj: any object to ask with."""
    if not name.isidentifier():
        return False
    if not hasattr(obj, "evalExpression"):      # a feature's own size, dressed as a sketch: its name stays
        return True
    if name not in _KNOWN:
        try:
            obj.evalExpression("Constraints." + name)
            _KNOWN[name] = True
        except Exception as error:              # a dimension it does not find is another error
            _KNOWN[name] = type(error).__name__ != "ParserError"
    return _KNOWN[name]


def unread(text):
    """The dimension's name in text (FreeCAD's error with a formula) that it reads as a unit, or ""."""
    objects = getattr(App.ActiveDocument, "Objects", None)
    return next((m.group("name") for m in _REF.finditer(text) if objects and not fits(objects[0], m.group("name"))), "")


def fitting(sketch, name):
    """name as FreeCAD can read it, free in the sketch: W_, else W_2."""
    others = {c.Name for c in sketch.Constraints}
    first = new = name + "_"
    n = 1
    while new in others or not fits(sketch, new):
        n += 1
        new = "%s%d" % (first, n)
    return new


# ------------------------------------------------------------------------------------------ files that have one already
# In a table FreeCAD keeps such a formula as text ("'=Sketch.Constraints.W * 2"). The dimension can be in another file.
_IN_XML = re.compile(rb'(?:path|expression|content)="[^"]*?Constraints\.[^"]*"')
_NAMES = re.compile(r"Constraints\.([^\W\d]\w*)")
_OURS = re.compile(r"(.+?)_\d*$")           # W_, W_2: what fitting() makes of W
_WAITING = []                               # opened documents with a formula on a file that is still being read


def _old_name(name):
    """W for W_ and W_2."""
    m = _OURS.match(name)
    return m.group(1) if m else ""


def _concerned(doc, data):
    """Whether a formula in the file has a name FreeCAD cannot read, or one that was made from such a name."""
    if not doc.Objects:
        return False
    names = {n for m in _IN_XML.finditer(data) for n in _NAMES.findall(m.group(0).decode("utf-8", "replace"))}
    return any(not fits(doc.Objects[0], n) or (_old_name(n) and not fits(doc.Objects[0], _old_name(n))) for n in names)


def _links(prop):
    """[(file, what the document was called at the last save, its label then)] of the files a property links."""
    called = {}
    for m in prop.iter("DocMap"):
        called[m.get("index")] = m.get("name") or "", m.get("label") or ""
    return [(x.get("file"),) + called.get(str(i), ("", "")) for i, x in enumerate(prop.iter("XLink")) if x.get("file")]


def _in_file(data):
    """[(object's name, "" or its table's cell, path, formula, comment, _links() of the formula)] as the file has them."""
    out = []
    for o in ElementTree.fromstring(data).find("ObjectData").findall("Object"):
        for p in o.iter("Property"):
            if p.get("name") not in ("ExpressionEngine", "cells"):
                continue
            files = _links(p)
            out += [(o.get("name"), "", e.get("path") or "", e.get("expression") or "", e.get("comment") or "", files)
                    for e in p.iter("Expression")]
            out += [(o.get("name"), c.get("address") or "", "", c.get("content") or "", "", files)
                    for c in p.iter("Cell") if (c.get("content") or "").startswith("=")]
    return out


def _same_file(one, other):
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def _document(doc, word, files):
    """The open document a formula of doc means with word (PB in PB#Sketch.Constraints.W), or None."""
    if not word:
        return doc
    label = re.sub(r"\\(.)", r"\1", word[2:-2]) if word.startswith("<<") else None
    # the file says which one it means: beside a copy, PB.FCStd can be called PB1 and PB1.FCStd PB2, now or at the last save
    meant = {f for f, name, its_label in files if (its_label == label if label is not None else name == word)}
    paths = [os.path.join(os.path.dirname(doc.FileName), f) for f in (meant if len(meant) == 1 else [f for f, *_ in files])]
    there = [d for d in App.listDocuments().values() if d.FileName and any(_same_file(d.FileName, p) for p in paths)]
    if len(meant) == 1:
        return there[0] if there else None
    named = [d for d in there if (d.Label == label if label is not None else d.Name == word)]
    if not named and label is None:             # a copy of the file is open too: this one was called PB1 at opening
        named = [d for d in there if re.sub(r"\W", "_", os.path.splitext(os.path.basename(d.FileName))[0]).lstrip("_") == word.lstrip("_")]
        named = named if len(named) == 1 else []
    return (named or (there if len(there) == 1 else [None]))[0]


def _sketch(doc, owner, own):
    """The sketch a formula of the object own means with owner (a name, <<a label>> or nothing), or None."""
    if owner and owner.startswith("<<"):
        label = re.sub(r"\\(.)", r"\1", owner[2:-2])
        found = next((o for o in doc.getObjectsByLabel(label)), None)
    else:
        found = doc.getObject(owner or own)
    return found if found is not None and found.isDerivedFrom(SKETCH) else None


class _Names:
    """What the dimensions in the formulas of doc's file have to be called."""

    def __init__(self, doc):
        self.doc, self.new, self.missing = doc, {}, False

    def of(self, sketch, name):
        """The name a formula can use for the dimension; "" when the one it has is right, or there is no such one."""
        key = sketch.Document.Name, sketch.Name, name
        if key not in self.new:
            there = [c.Name for c in sketch.Constraints if c.Name]
            if fits(sketch, name):          # W_ in the formula, W in its file: that one was not saved since
                old = _old_name(name)
                wanted = name if name not in there and old in there and not fits(sketch, old) else ""
                rename = old
            elif name in there:
                wanted, rename = fitting(sketch, name), name
            else:                           # its file has the new name already
                wanted, rename = next((n for n in there if _old_name(n) == name and fits(sketch, n)), ""), ""
            if wanted and rename:
                from . import dimensionpm
                dimensionpm.rename(sketch, _index(sketch, rename), wanted)
                App.Console.PrintMessage("FreeCAD: %s: the dimension %s of %s is called %s now, because FreeCAD reads %s "
                                         "in a formula as a unit\n" % (sketch.Document.Label, rename, sketch.Label, wanted, rename))
            self.new[key] = wanted
        return self.new[key]

    def text(self, text, own, files):
        """(the formula with the names of now, the documents of the dimensions that have another name)"""
        docs, waits = [], []

        def one(m):
            other = _document(self.doc, m.group("doc"), files)
            if getattr(other, "Restoring", False):
                waits.append(other)
            if other is None or waits:
                return m.group(0)
            sketch = _sketch(other, m.group("owner"), own)
            name = sketch is not None and self.of(sketch, m.group("name"))
            if not name:
                return m.group(0)
            docs.append(other)
            out = m.group(0)[:-len(m.group("name"))] + name
            if m.group("doc") and not m.group("doc").startswith("<<"):
                out = other.Name + out[len(m.group("doc")):]
            return out

        new = _REF.sub(one, text)
        if waits:
            self.missing = True
            return text, []
        return new, docs


def _index(sketch, name):
    return next(i for i, c in enumerate(sketch.Constraints) if c.Name == name)


def _value(obj, text):
    try:
        value = obj.evalExpression(text)
        return float(getattr(value, "Value", value))
    except Exception:
        return None


def _differ(now, was):
    return now is None or was is None or abs(now - was) > 1e-7 * max(1.0, abs(now))


def _another_size(obj):
    """Whether a formula of obj gives another size than obj has."""
    if obj.TypeId == "Spreadsheet::Sheet":
        cells = [(c, obj.getContents(c)) for c in obj.getUsedCells()]
        return any(_differ(_value(obj, text[1:]), _value(obj, c)) for c, text in cells if text.startswith("="))
    return any(_differ(_value(obj, text), _value(obj, path)) for path, text in obj.ExpressionEngine)


def _settle(resting, changed=()):
    """Nothing to rebuild where the sizes are the formulas' already."""
    for obj in changed:
        obj.touch()
    for obj in resting:
        if obj not in changed and "Touched" in obj.State and not _another_size(obj):
            obj.purgeTouched()


def bring_back(doc, data=None):
    """The formulas that FreeCAD could not read from the file, given again.
    (how many, the objects whose size is another one in the meantime, whether a file they need is not there yet)"""
    if data is None:
        data = _data(doc)
    if not data or not _concerned(doc, data):
        return 0, [], False
    names, n, changed = _Names(doc), 0, []
    for own, cell, path, text, comment, files in _in_file(data):
        obj = doc.getObject(own)
        if obj is None:
            continue
        if cell:
            if obj.getContents(cell) != "'" + text:     # read, or another one since
                names.text(text, own, files)
                continue
            new, docs = names.text(text, own, files)
            if not docs:
                continue
            obj.set(cell, new)
            obj.recompute()
            n += 1
            if any(d is not doc for d in docs):
                changed += [o for o in obj.InList if _another_size(o)]
            continue
        lost = path.lstrip(".") not in [p.lstrip(".") for p, _e in obj.ExpressionEngine]
        new, docs = names.text(text, own, files)
        if path.startswith((".Constraints.", "Constraints.")) and obj.isDerivedFrom(SKETCH):
            head, _dot, name = path.rpartition(".")
            right = names.of(obj, name)
            if right:
                path, lost = "%s.%s" % (head, right), lost and right not in [
                    p.rpartition(".")[2] for p, _e in obj.ExpressionEngine]
                docs.append(doc)
        if not lost or not docs:
            continue
        try:
            obj.setExpression(path, new, comment)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s: a formula in the file could not be read: %s\n" % (obj.Label, error))
            continue
        n += 1
        if any(d is not doc for d in docs):             # the other file may have been changed since
            if _differ(_value(obj, new), _value(obj, path)):
                changed.append(obj)
    if n:
        App.Console.PrintMessage("FreeCAD: %s: %d formula%s brought back\n" % (doc.Label, n, "" if n == 1 else "s"))
    return n, changed, names.missing


def _data(doc):
    """Document.xml of doc's file."""
    if not doc.FileName or not zipfile.is_zipfile(doc.FileName):
        return b""
    with zipfile.ZipFile(doc.FileName) as z:
        return z.read("Document.xml") if "Document.xml" in z.namelist() else b""


def _follow(doc):
    """doc is open now, or read again as a whole: formulas in the other open files can have a dimension's new name
    already, when doc was not saved with it."""
    old = [(sketch, c.Name) for sketch in doc.findObjects(SKETCH) for c in sketch.Constraints
           if c.Name and c.Name.isidentifier() and not fits(sketch, c.Name)]
    others = [d for d in App.listDocuments().values() if d is not doc and d.FileName and not getattr(d, "Restoring", False)]
    if not old or not others:
        return
    from . import cleanopen
    for d in others:
        names = _Names(d)
        texts = [(o, e) for o in d.Objects for _p, e in o.ExpressionEngine]
        texts += [(o, o.getContents(c)) for o in d.findObjects("Spreadsheet::Sheet") for c in o.getUsedCells()]
        for obj, text in texts:
            if "#" in text and "Constraints." in text:
                resting = [o for o in doc.Objects + d.Objects if "Touched" not in o.State]
                with cleanopen.unchanged(doc), cleanopen.unchanged(d):
                    if names.text(text, obj.Name, [(doc.FileName, "", "")])[1]:
                        _settle(resting)


def _restore(doc):
    """doc's formulas again, with every open document as it was: not edited, and nothing to rebuild that was not."""
    data = _data(doc)
    if not data or not _concerned(doc, data):
        return False
    from . import cleanopen
    docs = [d for d in App.listDocuments().values() if not getattr(d, "Restoring", False)]
    resting = [o for d in docs for o in d.Objects if "Touched" not in o.State]
    with contextlib.ExitStack() as stack:
        for d in docs:
            stack.enter_context(cleanopen.unchanged(d))
        _n, changed, missing = bring_back(doc, data)
        _settle(resting, changed)
    return missing


def _quietly(job, doc):
    try:
        return job(doc)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: the formulas of %s need a look: %s\n" % (doc.Label, error))
        return False


def _opened(doc):
    open_now = App.listDocuments()
    todo = [d for d in _WAITING if open_now.get(d[0]) is d[1]]
    del _WAITING[:]
    if doc.FileName:
        todo.append((doc.Name, doc))
        _quietly(_follow, doc)
    for name, d in todo:
        if _quietly(_restore, d):
            _WAITING.append((name, d))


def install():
    if not _INSTALLED:
        from . import restorehook
        _INSTALLED.append(_opened)
        restorehook.on_restored(_opened)
