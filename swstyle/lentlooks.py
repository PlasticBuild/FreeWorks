# SPDX-License-Identifier: LGPL-2.1-or-later
"""The looks an open page of an assembly lends to components: the Mate page shows the first pick see-through,
Edit Feature on a component pattern hides the instances it is about to replace, Collision Detection paints red,
Interference Detection and Assembly Visualization restyle all components, Edit Component may grey the others.

Those are only for the screen, and the page takes them back when it closes. FreeCAD writes what is on the
screen, so a file saved in the meantime opened with see-through, red or hidden components, and nothing there
takes that back. pagesave gives the components their own look for as long as the file is written.
"""
import sys

from . import linkmat

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _module(name):
    return sys.modules.get("%s.%s" % (__package__, name))       # not loaded: it lent nothing


def _of_page(panel, doc):
    """(component, {what: its own value}) of the open assembly page."""
    faded = getattr(panel, "faded", None)
    if isinstance(faded, tuple):                # Mate: the first pick
        yield faded[0], {"look": faded[1]}
    elif isinstance(faded, dict):               # Interference Detection, Clearance, Hole Alignment
        for comp, old in faded.items():
            yield comp, {"look": old}
    styled = getattr(panel, "styled", None)
    if isinstance(styled, dict):
        for comp, (prop, value) in styled.items():
            yield comp, {prop: value}
    lit = getattr(getattr(panel, "watch", None), "lit", None)
    if lit and panel.asm.Document is doc:       # Move / Rotate Component: what collides, kept by name
        for name, old in lit.items():
            yield doc.getObject(name), {"look": old}
    for comp in getattr(getattr(panel, "preview", None), "hidden", None) or ():     # component patterns
        yield comp, {"Visibility": True}


def _lent(doc):
    """(component, {what: its own value}), the look lent last first."""
    ui = _module("asmui")
    see = ui._smart.get("see") if ui is not None else None
    if see is not None:                         # SmartMates: the component being dragged
        yield see[0], {"look": see[1:]}
    rows = _module("asmfmoptions")
    if rows is not None and rows.HOVER.shown is not None:       # a hidden component, shown while the pointer is on its row
        yield rows.HOVER.shown[0], {"look": rows.HOVER.shown[1], "Visibility": False}
    pages = _module("asmpm")
    if pages is not None and pages.OPEN is not None:
        yield from _of_page(pages.OPEN, doc)
    tab = _module("asmvistab")
    page = tab.STATE.get("page") if tab is not None else None
    for comp, old in dict(getattr(page, "saved", None) or {}).items():          # Assembly Visualization
        yield comp, {"look": old}
    colours = _module("asmrefopts")
    for comp, override, material in list(colours._EDIT.values()) if colours is not None else ():
        yield comp, {"look": (override, material)}
    edit = _module("asmtools")
    if edit is not None and edit.editing():     # Edit Component: the other components
        for comp, old in dict(edit.editing()[2] or {}).items():
            yield comp, {"look": old}


def _read(comp, what):
    vo = comp.ViewObject
    if what == "look":
        return bool(vo.OverrideMaterial), linkmat.get(vo)
    return getattr(vo, what)


def _write(comp, what, value):
    vo = comp.ViewObject
    if what == "look":
        override, material = value
        if material is not None and hasattr(vo, "OverrideMaterial"):
            linkmat.put(vo, material)
        if override is not None and bool(vo.OverrideMaterial) != bool(override):
            vo.OverrideMaterial = bool(override)
    elif getattr(vo, what) != value:
        setattr(vo, what, value)


def take_back(doc):
    """Each component of doc gets its own look. Returns what lend() needs to put the lent looks on again."""
    own = {}
    for comp, looks in _lent(doc):
        try:
            if comp is None or comp.Document is not doc:
                continue
            for what, value in looks.items():
                own[(comp.Name, what)] = value      # lent twice: the one below is its own
        except Exception as err:                    # deleted meanwhile
            _fw_log("lentlooks.py:lent", err)
    lent = []
    for (name, what), value in own.items():
        comp = doc.getObject(name)
        try:
            lent.append((name, what, _read(comp, what)))
            _write(comp, what, value)
        except Exception as err:
            _fw_log("lentlooks.py:take back", err)
    return lent


def lend(doc, lent):
    for name, what, value in lent:
        comp = doc.getObject(name)
        if comp is None:
            continue
        try:
            _write(comp, what, value)
        except Exception as err:
            _fw_log("lentlooks.py:lend", err)
