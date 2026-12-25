# SPDX-License-Identifier: LGPL-2.1-or-later
"""An IFC file of a building, by FreeCAD's own writer, with round faces that are round.

FreeCAD's IFC writer turns a solid with round faces into triangles, after it has scaled the solid to metres (or feet),
and allows them to be 1 off: one metre, not one millimetre. A shaft became a square bar with 64 % of its volume and
every hole a square one. Here the same writer gets its triangles as fine as in an STL file at Fine."""
import math

DEVIATION, ANGLE = 0.05, 10.0       # mm and degrees, STL's Fine
SHARE = 1e-4                        # of the size, for large shapes: a 4 m ball at 0.05 mm is 400,000 triangles
PRECISION = 1e-6                    # stated in the file. FreeCAD's 1e-5 (0.01 mm) is longer than the triangles of a 0.1 mm round: readers drop them


class _Settings:
    """FreeCAD's own settings, with the one that asks importDAE.triangulate for the triangles switched on."""

    def __init__(self, params):
        self._params = params

    def __getattr__(self, name):
        return getattr(self._params, name)

    def get_param_arch(self, name, *args, **kwargs):
        return name == "ifcUseDaeOptions" or self._params.get_param_arch(name, *args, **kwargs)


def triangles(shape, scale=1):
    """(points, triangles) of shape, which has scale units to the millimetre."""
    from . import meshsafe
    fine = max(DEVIATION * scale, SHARE * shape.BoundBox.DiagonalLength)
    mesh = meshsafe.mesh(shape, fine, math.radians(ANGLE))
    if not mesh.CountFacets:
        raise RuntimeError("a round face could not be turned into triangles")
    return mesh.Topology


def _finer(creator):
    """FreeCAD's maker of the file's context, stating the finer precision."""
    make = creator.createGeometricRepresentationContext

    def context(self):
        made = make(self)
        made.Precision = PRECISION
        return made
    return make, context


def export(objs, path, schema):
    from importers import exportIFC, exportIFCHelper, importDAE
    from . import fcupdate
    if not fcupdate.fits("Round faces in IFC files"):
        return exportIFC.export(objs, path, preferences=dict(exportIFC.getPreferences(), SCHEMA=schema))
    params, triangulate, curve = exportIFC.params, importDAE.triangulate, exportIFC.createCurve
    creator = exportIFCHelper.ContextCreator
    make, context = _finer(creator)
    settings = dict(exportIFC.getPreferences(), SCHEMA=schema)
    try:
        if schema == "IFC2X3":      # its lines are written with an entity that only IFC 4 has, and nothing is written
            exportIFC.createCurve = exportIFC.createCurveWithArcs
        if not (params.get_param_arch("ifcUseDaeOptions") or params.get_param_arch("ifcJoinCoplanarFacets")):
            # else the user picked another way in FreeCAD's IFC preferences
            scale = settings["SCALE_FACTOR"]
            exportIFC.params, importDAE.triangulate = _Settings(params), lambda shape: triangles(shape, scale)
            creator.createGeometricRepresentationContext = context
        return exportIFC.export(objs, path, preferences=settings)
    finally:
        exportIFC.params, importDAE.triangulate, exportIFC.createCurve = params, triangulate, curve
        creator.createGeometricRepresentationContext = make
