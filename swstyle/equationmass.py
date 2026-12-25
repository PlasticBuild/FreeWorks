# SPDX-License-Identifier: LGPL-2.1-or-later
"""Volume, surface area, mass, center of mass and moments of inertia in an equation, right for every kind of face.

An equation is worked out by FreeCAD, which reads these numbers live from the body's shape. They are off where a face is a
spline of several pieces (see exactmass.py). What is missing is kept on the body, in the hidden property FwExact: the volume
and the area as a share of FreeCAD's own, the rest as a difference. The equation takes it in, <<Body>>.Shape.Volume *
<<Body>>.FwExact[0], and stays live. It is set anew each time the body is built, before anything that reads it.

Without FreeWorks, or in an older version, the equation still works: the last share is used for a changed part. Only a body
that an equation measures gets the property. An equation from an older version is as it was until the Equations box is
confirmed with OK."""

import math

import FreeCAD as App

NAME = "FwExact"
VOLUME, AREA, CENTER, INERTIA, SEEN = 0, 1, 2, 5, 11       # places in the list; SEEN: the volume and area FreeCAD gave
MOMENTS = ("A11", "A22", "A33", "A12", "A13", "A23")
PLAIN = [1.0, 1.0] + [0.0] * 9


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeWorks %s: %r\n" % (site, err))
    except Exception:
        pass


def moment(i, j):
    """The place of the moment of inertia of row i and column j (1 to 3) in the list."""
    return INERTIA + MOMENTS.index("A%d%d" % (min(i, j), max(i, j)))


def _values(shape):
    from . import exactmass
    solids = shape.Solids
    own = [exactmass.of(solid) for solid in solids]
    out = list(PLAIN)
    if not all(a is b for a, b in zip(own, solids)):
        volume, area = exactmass.total(shape)
        if shape.Volume and shape.Area:
            out[VOLUME], out[AREA] = volume / shape.Volume, area / shape.Area
        try:
            center = sum((m.CenterOfMass * m.Volume for m in own), App.Vector()) * (1.0 / sum(m.Volume for m in own))
            out[CENTER:CENTER + 3] = list(center - shape.CenterOfMass)
        except Exception as err:            # FreeCAD has none for this shape: no equation reads it
            _fw_log("equationmass.center", err)
        if len(solids) == 1:
            right, plain = own[0].MatrixOfInertia, solids[0].MatrixOfInertia
            out[INERTIA:INERTIA + 6] = [getattr(right, name) - getattr(plain, name) for name in MOMENTS]
    return out + [shape.Volume, shape.Area]


def _set(body):
    shape = body.Shape
    if not shape.isNull():
        values = _values(shape)
        if list(getattr(body, NAME)) != values:
            setattr(body, NAME, values)


def ensure(body):
    """The body has the property, with the numbers of its shape as it is now."""
    if NAME not in body.PropertiesList:
        # Output: a new value alone does not mean that the body has to be built again
        body.addProperty("App::PropertyFloatList", NAME, "Base", "What FreeCAD's volume, area, center of mass and moments of "
                         "inertia are off by, for equations", 8, True, True)
        setattr(body, NAME, PLAIN + [0.0, 0.0])
    _set(body)


class _Observer(object):
    def slotRecomputedObject(self, obj):
        # FreeCAD calls this right after the body was built, before it works out what depends on it
        try:
            if hasattr(obj, NAME) and "Invalid" not in obj.State:
                _set(obj)
        except Exception as err:
            _fw_log("equationmass.built", err)


def opened(doc):
    """The body was changed and saved without FreeWorks, or in an older version: the equations are worked out anew with
    the next rebuild."""
    for obj in doc.Objects:
        try:
            if hasattr(obj, NAME) and not obj.Shape.isNull():
                now = obj.Shape.Volume, obj.Shape.Area          # (a file keeps a shape to about 15 digits)
                if not all(math.isclose(a, b, rel_tol=1e-9) for a, b in zip(getattr(obj, NAME)[SEEN:], now)):
                    _set(obj)
                    obj.touch()
        except Exception as err:
            _fw_log("equationmass.opened", err)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Observer()
        App.addDocumentObserver(WATCH[0])
        from . import restorehook
        restorehook.on_restored(opened)         # FreeCAD 26.3 does not call slotFinishRestoreDocument
