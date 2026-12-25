# SPDX-License-Identifier: LGPL-2.1-or-later
"""Document properties (Meta: custom properties, FreeWorks' own rows) changed in an Undo step.

FreeCAD's Undo leaves a document's own properties out: after Undo the table or the dimensions were as before, the property
they had set was not. with keeps(doc): what the block writes in the properties of doc (and of others, a drawing's model)
belongs to doc's step under way: a mark on doc's first sheet goes back and forth with Undo and Redo, and the properties
follow the mark. A property changed again since is left alone.
"""

import uuid
from contextlib import contextmanager

import FreeCAD as App

MARK = "SWMetaStep"
_STEPS = {}             # {mark: (the mark before it, [((document's name, Uid), key, old, new)])}; old or new None: no such property
_SEEN = {}              # {document name: {sheet name: its mark now}}: a deleted sheet takes its mark along until Undo


def _sheet(doc):
    return next((o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"), None)


@contextmanager
def keeps(doc, others=()):
    docs = [doc] + [d for d in others if d is not doc]
    before = [dict(d.Meta) for d in docs]
    try:
        yield
    finally:
        changes = []
        for d, old in zip(docs, before):
            new = dict(d.Meta)
            changes += [((d.Name, d.Uid), k, old.get(k), new.get(k)) for k in sorted(set(old) | set(new)) if old.get(k) != new.get(k)]
        sheet = _sheet(doc)
        if changes and sheet is not None and (doc.HasPendingTransaction or doc.getBookedTransactionID()):
            _install()
            if MARK not in sheet.PropertiesList:
                sheet.addProperty("App::PropertyString", MARK, "FreeCAD", "the last step that changed document properties")
                sheet.setPropertyStatus(MARK, "Hidden")
            was, now = getattr(sheet, MARK), uuid.uuid4().hex
            _STEPS[now] = (was, changes)
            setattr(sheet, MARK, now)
            _SEEN.setdefault(doc.Name, {})[sheet.Name] = now


def _document(name, uid):
    """The document itself, not a copy of its file (that has the same Uid); closed and opened again it has another name."""
    same = [d for d in App.listDocuments().values() if d.Uid == uid]
    return next((d for d in same if d.Name == name), same[0] if same else None)


def _write(changes, back):
    for at in {c[0] for c in changes}:
        doc = _document(*at)
        if doc is None:
            continue
        meta = dict(doc.Meta)
        for where, key, old, new in changes:
            here, there = (new, old) if back else (old, new)
            if where != at or meta.get(key) != here:
                continue
            if there is None:
                del meta[key]
            else:
                meta[key] = there
        doc.Meta = meta


def _moved(doc):
    """[(sheet name, the mark seen last, its mark now)] of the sheets that are there."""
    seen = _SEEN.get(doc.Name, {})
    out = [(n, was, str(getattr(doc.getObject(n), MARK, "") or "")) for n, was in seen.items() if doc.getObject(n) is not None]
    seen.update((n, now) for n, _was, now in out)
    return out


class _Follow:
    def slotUndoDocument(self, doc):
        for _name, was, now in _moved(doc):
            while was in _STEPS and was != now:
                was, changes = _STEPS[was]
                _write(changes, True)

    def slotRedoDocument(self, doc):
        for _name, was, now in _moved(doc):
            todo, at = [], now
            while at in _STEPS and at != was:
                at, changes = _STEPS[at]
                todo.insert(0, changes)
            for changes in todo:
                _write(changes, False)

    def slotDeletedDocument(self, doc):
        _SEEN.pop(doc.Name, None)


_INSTALLED = []


def _install():
    if not _INSTALLED:
        _INSTALLED.append(_Follow())
        App.addDocumentObserver(_INSTALLED[0])
