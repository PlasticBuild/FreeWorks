# SPDX-License-Identifier: LGPL-2.1-or-later
"""Replace Components: a sub-assembly by a part, or a part by a sub-assembly (0.5.5).
FreeCAD shows a part and a sub-assembly with two kinds of component (App::Link and Assembly::AssemblyLink). Pointed at
the other kind, a component kept what it showed before: only its name in the tree changed. Here a component of the
right kind takes the place of the old one: the same name, position, row in the tree and settings, and everything that
used the old one uses it. All of it belongs to the caller's undo step."""
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


from . import asmcore as ac

_ADDED = 21         # the status number of a property that was added to an object
# what a component says of the part it showed: the configuration, how it was loaded, a copy kept in the assembly
_OF_THE_OLD = ("FwConfiguration", "FwReferencedConfiguration", "FwReferencedDisplayState", "FwLightweight",
               "FwLightStamp", "FwThreadDisplay", "FwVirtual", "FwPublishedFrom", "FwBlockTie", "FwFixedFlexible",
               "FwGraphicsHidden", "FwUnloaded")


class _Here:
    """Stands for the component in a value, as long as there is none."""


def other_kind(comp, target):
    """The component shows a part and target is an assembly, or the other way round."""
    return target is not None and ac.is_subassembly(comp) != (target.TypeId == "Assembly::AssemblyObject")


def _put(value, old, new):
    if value is old:
        return new
    if isinstance(value, (list, tuple)):
        return type(value)([_put(x, old, new) for x in value])
    return value


def _holds(value, comp):
    return value is comp or isinstance(value, (list, tuple)) and any(_holds(x, comp) for x in value)


def _still(value):
    """A list without the objects that went with the old component (what a sub-assembly held)."""
    def there(x):
        o = x[0] if isinstance(x, tuple) and x else x
        try:
            return not hasattr(o, "TypeId") or o.Document.getObject(o.Name) is o
        except (ReferenceError, RuntimeError, AttributeError):
            return False
    return [x for x in value if there(x)] if isinstance(value, list) else value


def _users(comp):
    """[(object, property, value)] of all that use the component in its document, _Here in its place. A folder or a
    pattern holds its components by hidden links, which are not in InList."""
    out = []
    for o in comp.Document.Objects:
        if o is comp:
            continue
        for prop in o.PropertiesList:
            if "Link" in o.getTypeIdOfProperty(prop) and not prop.startswith("_") \
                    and _holds(getattr(o, prop, None), comp):
                out.append((o, prop, _put(getattr(o, prop), comp, _Here)))
    return out


def _formulas(comp):
    """[(object, property, formula)]: the component's own, and those that read something of it."""
    return [(o, path, text) for o in [comp] + [x for x in set(comp.InList) if x.Document is comp.Document]
            for path, text in getattr(o, "ExpressionEngine", None) or ()
            if o is comp or comp.Name in text or comp.Label in text]


def _settings(comp):
    """[(property, type, group, text, status, value)] of what was set for this component in this assembly."""
    return [(p, comp.getTypeIdOfProperty(p), comp.getGroupOfProperty(p), comp.getDocumentationOfProperty(p),
             comp.getEditorMode(p), "Hidden" in comp.getPropertyStatus(p), getattr(comp, p))
            for p in comp.PropertiesList
            if _ADDED in comp.getPropertyStatus(p) and not p.startswith("_") and p not in _OF_THE_OLD]


def _look(comp, visible):
    """The component's own colour, see-through and display style on the screen again."""
    if comp.ViewObject is None:
        comp.Visibility = visible
        return
    comp.ViewObject.Visibility = visible
    from . import asmappearance, asmcomp, asmmenu
    if asmmenu.transparent(comp):
        setattr(comp, asmmenu.TRANSPARENT_PROP, False)
        asmmenu.change_transparency(comp)
    elif asmappearance.own(comp) is not None:
        asmappearance.paint(comp)
    if getattr(comp, asmcomp.DISPLAY_PROP, ""):
        asmcomp.component_display(comp, getattr(comp, asmcomp.DISPLAY_PROP))


def instead(asm, comp, target):
    """The new component that shows target where comp was. comp is gone afterwards."""
    from . import asmreorg
    if ac.is_flexible(comp):
        ac.set_flexible(asm, comp, False)       # its mates hold the parts in it: on the sub-assembly again
    name, label, place = comp.Name, comp.Label, comp.Placement
    visible = comp.ViewObject.Visibility if comp.ViewObject is not None else comp.Visibility
    settings, users, formulas = _settings(comp), _users(comp), _formulas(comp)
    asmreorg.take_away(comp)
    sub = target.TypeId == "Assembly::AssemblyObject"
    new = asm.newObject("Assembly::AssemblyLink" if sub else "App::Link", name)
    new.LinkedObject = target
    new.Label = label
    new.Placement = place
    if sub:
        new.Rigid = True
    for prop, kind, group, text, mode, hidden, value in settings:
        try:
            if prop not in new.PropertiesList:
                new.addProperty(kind, prop, group, text)
            setattr(new, prop, value)
            new.setEditorMode(prop, mode)
            if hidden:
                new.setPropertyStatus(prop, "Hidden")
        except Exception as err:
            _fw_log("asmreplacekind.py:setting " + prop, err)
    new.recompute()             # a sub-assembly gets its parts
    for o, prop, value in users:
        try:
            setattr(o, prop, _still(_put(value, _Here, new)))
        except Exception as err:
            _fw_log("asmreplacekind.py:%s.%s" % (o.Name, prop), err)
    for o, path, text in formulas:
        try:
            (new if o is comp else o).setExpression(path, text)
        except Exception as err:
            _fw_log("asmreplacekind.py:formula", err)
    _look(new, visible)
    return new
