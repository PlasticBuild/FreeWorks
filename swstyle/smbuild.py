# SPDX-License-Identifier: LGPL-2.1-or-later
"""The rebuild of a sheet metal page, left out when the feature stands there built with the same settings.

A page writes all its settings to the feature at every change and once more on OK. FreeCAD marks a feature as changed
when a property is set, also to the value it has: OK built a flange again that was on screen already."""

import FreeCAD as App


def _plain(value):
    if hasattr(value, "Value") and hasattr(value, "Unit"):
        return value.Value
    if isinstance(value, App.DocumentObject):
        return value.Name
    if isinstance(value, App.Vector):
        return tuple(value)
    if isinstance(value, App.Placement):
        return tuple(value.Base) + value.Rotation.Q
    if isinstance(value, (list, tuple)):
        return tuple(_plain(v) for v in value)
    if isinstance(value, dict):
        return tuple((k, _plain(v)) for k, v in sorted(value.items()))
    return value if value is None or isinstance(value, (bool, int, float, str)) else repr(value)


def settings(obj):
    """Every property of obj but its shapes and its look, to compare."""
    return {p: _plain(getattr(obj, p)) for p in obj.PropertiesList if p != "Visibility"
            and obj.getTypeIdOfProperty(p) not in ("Part::PropertyPartShape", "Materials::PropertyMaterial")}


def rebuild(page, obj, idle=()):
    """Recomputes the document. obj itself is left out when this page built it with the same settings; a change in
    what it stands on still builds it. idle: the properties that have no effect now."""
    def now():
        return {p: v for p, v in settings(obj).items() if p not in idle}
    from . import configedits
    configedits.keep(obj)       # a number set per configuration goes into the one shown, else its old one comes back
    if getattr(page, "built_with", None) == now() and "Invalid" not in obj.State:
        obj.purgeTouched()
    obj.Document.recompute()
    page.built_with = now()
