# SPDX-License-Identifier: LGPL-2.1-or-later
"""A component with an assembly hole or cut that shows a configuration of its own.

FreeCAD keeps the copy of the part that shows another configuration on the component's own link (asmcfginst), and a component
with a cut links its cut body: a link does one of the two. So the copy hangs on a second, hidden link here, the cut body's
"holder", and the cut is made in what that one shows. The cut body's own link names the part itself, as without a configuration."""
from .asmfeature import BODY_PROP, _fw_log

import FreeCAD as App

HOLDER = "FwAsmCutConfiguration"        # on a cut body: the hidden link with the copy that it is made from


def _body(comp):
    """The cut body that a component of the assembly itself shows, or None."""
    if getattr(comp, "TypeId", "") != "App::Link":
        return None
    body = comp.LinkedObject
    if body is None or body.Document is not comp.Document or getattr(body, BODY_PROP, None) is None or \
            body.TypeId == "App::Link" or hasattr(body, "FwAsmCutWay"):
        return None
    return body


def holder(comp, make=False):
    """The link that has the configuration of comp: comp itself, or its cut body's holder. None: a cut without one."""
    body = _body(comp)
    if body is None:
        return comp
    return getattr(body, HOLDER, None) or (_make(body) if make else None)


def part(comp):
    """The part a cut component stands for, None when it has no cut."""
    body = _body(comp)
    return getattr(body, BODY_PROP) if body is not None else None


def shown(body):
    """What a cut body is made from: the part in the component's own configuration, or None (the part as it is)."""
    link = getattr(body, HOLDER, None)
    return link.LinkedObject if link is not None else None


def owner(link):
    """The component whose configuration a holder has, or link itself."""
    for body in link.InList:
        if getattr(body, HOLDER, None) is link:
            return next((c for c in body.InList if c.TypeId == "App::Link" and c.LinkedObject is body), link)
    return link


def _make(body):
    link = body.Document.addObject("App::Link", "AsmCutPart")
    link.LinkedObject = getattr(body, BODY_PROP)
    link.Label = body.Label
    if App.GuiUp and link.ViewObject is not None:
        link.ViewObject.ShowInTree = False
        link.ViewObject.Visibility = False
    if HOLDER not in body.PropertiesList:
        body.addProperty("App::PropertyLink", HOLDER, "FreeCAD", "The part in the component's own configuration", 4 | 16)
    setattr(body, HOLDER, link)
    return link


def take(comp, body):
    """comp is about to show its new cut body: the configuration that it shows goes over to the body."""
    from . import asmcfginst, asmfeature
    if not asmcfginst.has_copy(comp):
        return
    name = asmcfginst.configuration(comp)
    asmcfginst.free(comp, asmfeature._in_step(comp.Document))
    if name in asmcfginst.names(comp) and name != asmcfginst.configuration(comp):
        asmcfginst.show(_make(body), name)


def give(comp, body):
    """comp shows its whole part again, its cut body goes: the configuration goes back to the component."""
    from . import asmcfginst
    link = getattr(body, HOLDER, None)
    if link is not None and asmcfginst.has_copy(link):
        asmcfginst.show(comp, asmcfginst.configuration(link))


def same(body, comp):
    """body, left over from before, is a cut of what comp shows now."""
    from . import asmcfginst
    link = getattr(body, HOLDER, None)
    copy = link is not None and asmcfginst.has_copy(link)
    return getattr(body, BODY_PROP) is asmcfginst.source(comp) and copy == asmcfginst.has_copy(comp) and \
        (not copy or asmcfginst.configuration(link) == asmcfginst.configuration(comp))


def drop(body):
    """Before a cut body is deleted, inside a step."""
    from . import asmcfginst
    link = getattr(body, HOLDER, None)
    if link is None:
        return
    try:
        asmcfginst.free(link)
        setattr(body, HOLDER, None)
        body.Document.removeObject(link.Name)
    except Exception as err:
        _fw_log("asmcutcfg.py:drop", err)
