# SPDX-License-Identifier: LGPL-2.1-or-later
"""A component's own colour (an App::Link's view material), on FreeCAD 1.1 and 26.3.

FreeCAD 1.1: the link's view provider has ShapeMaterial, one App.Material, used when OverrideMaterial is on.
FreeCAD 26.3: the same is ShapeAppearance, a list of App.Material whose first one is the link's colour (old files
are moved over when they open). These read and write it on both; on anything that is not a link view provider
(no OverrideMaterial) they do what reading ShapeMaterial did before: get() gives None, has() False."""
import FreeCAD as App

OLD = "ShapeMaterial"
NEW = "ShapeAppearance"


def _link_vp(vo):
    try:
        return vo is not None and hasattr(vo, "OverrideMaterial")
    except Exception:
        return False


def has(vo):
    """The view provider holds a link's own material (either name)."""
    try:
        if vo is None:
            return False
        props = vo.PropertiesList
        return OLD in props or (_link_vp(vo) and NEW in props)
    except Exception:
        return False


def get(vo, default=None):
    """The link's own material (an App.Material, a copy), else default."""
    try:
        if vo is None:
            return default
        props = vo.PropertiesList
        if OLD in props:
            return getattr(vo, OLD)
        if _link_vp(vo) and NEW in props:
            mats = getattr(vo, NEW)
            return mats[0] if mats else App.Material()
    except Exception:
        pass
    return default


def put(vo, material):
    """Sets the link's own material (does not touch OverrideMaterial)."""
    if material is None:
        return
    props = vo.PropertiesList
    if OLD in props:
        setattr(vo, OLD, material)
    elif _link_vp(vo) and NEW in props:
        mats = list(getattr(vo, NEW) or [])
        setattr(vo, NEW, [material] + mats[1:])   # keep any further materials; the first is the link's colour
    else:
        setattr(vo, OLD, material)          # the error FreeCAD gives, as before
