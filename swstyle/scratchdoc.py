# SPDX-License-Identifier: LGPL-2.1-or-later
"""Hidden working documents for geometry that should never touch an open part."""

import FreeCAD as App


def is_open(doc):
    # A user file can have the same name, even after our document closes.
    # Do not read properties on a FreeCAD wrapper that may have expired.
    return doc is not None and any(d is doc for d in App.listDocuments().values())


def document_properties(doc):
    """Copy editable document fields which need not create an Undo entry."""
    return (dict(doc.Meta), dict(doc.Material), doc.Company, doc.CreatedBy,
            doc.License, doc.LicenseURL, doc.LastModifiedBy, doc.Label,
            doc.Id, doc.CreationDate)


def pending_first_save(doc):
    """A private working path is not a completed first Save, even after a clean timer."""
    if not getattr(doc, "FileName", ""):
        return False
    import sys
    drawings = sys.modules.get(__package__ + ".drawings")
    if drawings is None:
        if not getattr(doc, "SWTempDrawing", ""):
            return False
        from . import drawings
    return bool(drawings.temp_path(doc))


def pending_save(doc):
    """Include unresolved writes even if the host cleared its GUI flag."""
    if pending_first_save(doc):
        return True
    # Look up only active writers. Do not load assembly UI during Close.
    import sys
    retry = getattr(sys.modules.get(__package__ + ".saveas"), "_reference_retry", None)
    if retry is not None and retry(doc):
        return True
    assembly = sys.modules.get(__package__ + ".asmpm")
    pending = getattr(assembly, "pending_link_save", None)
    return pending is not None and pending(doc)


def is_temporary(doc):
    """Use only with a retained creation result."""
    return bool(is_open(doc) and getattr(doc, "Temporary", False) and not doc.FileName
                and not getattr(doc, "Partial", False) and not getattr(doc, "Restoring", False))


def contains_only(doc, *expected):
    """Compare live wrappers before reading anything from a retained object."""
    if not is_temporary(doc):
        return False
    actual = doc.Objects
    return (len(actual) == len(expected)
            and all(any(obj is old for old in expected) for obj in actual))


def may_discard(doc, *expected):
    if not contains_only(doc, *expected) or getattr(doc, "Recomputing", False):
        return False
    if getattr(doc, "InList", ()):
        return False
    for item in expected:
        if any(not any(ref is member for member in expected) for ref in item.InList):
            return False
    return True


def close_temporary(doc, *expected):
    """An acquired filename, missing member or unplanned addition cancels cleanup."""
    if may_discard(doc, *expected):
        name = doc.Name
        if App.listDocuments().get(name) is doc:
            App.closeDocument(name)


def restore_active(previous, work):
    """Do not activate a replacement or undo a switch to an unrelated model."""
    if not is_open(previous):
        return False
    current = App.ActiveDocument
    if current is not None and current is not previous and current is not work:
        return False
    if current is not None and current is work and not is_temporary(work):
        return False
    if current is not previous:
        App.setActiveDocument(previous.Name)
    return App.ActiveDocument is previous and is_open(previous)


def _unit_destination(doc, preview):
    """Callers must establish creation or cache ownership before passing a destination."""
    if (not is_open(doc) or getattr(doc, "Partial", False) or getattr(doc, "Restoring", False)
            or getattr(doc, "Recomputing", False) or getattr(doc, "InList", ())):
        raise RuntimeError("The working document is unavailable or in use.")
    temporary, filename = bool(doc.Temporary), doc.FileName
    if preview and (not temporary or filename or doc.Objects):
        raise RuntimeError("The preview requires an empty, unsaved temporary document.")
    if (not temporary or filename) and doc.Objects:
        raise RuntimeError("The new output document is no longer empty.")
    if filename:
        # Only the registered fastener cache can have a private backing file.
        # Do not import the toolbox or infer ownership from the document name.
        import os
        import sys
        toolbox = sys.modules.get(__package__ + ".toolbox")
        path = getattr(toolbox, "_SCRATCH_FILE", None)
        if (not temporary or not path or not toolbox.is_scratch(doc)
                or os.path.normcase(os.path.normpath(filename)) != os.path.normcase(os.path.normpath(path))):
            raise RuntimeError("The unit destination has an unexpected backing file.")
    return doc.Name, temporary, filename


def match_units(doc, active, *, preview=False):
    # The GUI can copy a hidden document's schema to the active one on
    # addObject, marking the latter modified. Align before adding objects.
    before = _unit_destination(doc, preview)
    if active is None or active is doc:
        return
    if not is_open(active):
        raise RuntimeError("The source model closed during unit setup.")
    previous = App.ActiveDocument
    if preview and previous is not None and previous is not active and previous is not doc:
        raise RuntimeError("The active model changed before unit setup.")
    if hasattr(active, "UnitSystem"):
        target = active.UnitSystem
        if doc.UnitSystem != target:
            doc.UnitSystem = target
        if (_unit_destination(doc, preview) != before or not is_open(active)
                or doc.UnitSystem != target or active.UnitSystem != target):
            raise RuntimeError("The document or unit system changed during setup.")
    current = App.ActiveDocument
    if current is not None and current is not active and current is not doc and current is not previous:
        raise RuntimeError("The active model changed during unit setup.")


def new(name):
    """Create an independent temporary document even when name is taken."""
    active = App.ActiveDocument
    before = dict(App.listDocuments())
    # FreeCAD may return an existing temporary document, even for a
    # numbered suffix of an occupied ordinary document. Avoid both cases.
    if name in before:
        import uuid
        name += "_" + uuid.uuid4().hex
    if name in before:
        raise RuntimeError("The temporary document name is already in use.")
    doc = App.newDocument(name, hidden=True, temp=True)
    if (any(item is doc for item in before.values())
            or App.listDocuments().get(name) is not doc or not contains_only(doc)):
        raise RuntimeError("FreeCAD did not create a separate empty temporary document.")
    try:
        match_units(doc, active, preview=True)
        if not contains_only(doc):
            raise RuntimeError("The working document changed during unit setup.")
    except Exception:
        close_temporary(doc)
        raise
    return doc
