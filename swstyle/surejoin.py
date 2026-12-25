# SPDX-License-Identifier: LGPL-2.1-or-later
"""A boss joined to a part, or a cut made in it, with a look at the volume.

FreeCAD's booleans now and then give an empty part, or only the boss, or a part of endless size, and call it valid. Asked
again with copies, or with another tolerance, they may get it right; else the feature says so. Used by Thicken, Thickened Cut,
Boundary Boss and Boundary Cut.
"""
import FreeCAD as App

from . import copiesagain

TRIES = (1e-6, False), (1e-6, True), (0.0, True), (1e-5, True), (1e-4, True), (1e-3, True)      # tolerance, copies


def join(base, tool, first=1e-6):
    """base with tool joined to it."""
    return _made(False, base, tool, first)


def cut(base, tool, first=1e-6):
    """base without tool. Nothing may be left of it."""
    return _made(True, base, tool, first)


def _run(cuts, base, tool, slack, copies):
    if copies:
        base, tool = base.copy(), tool.copy()
    return base.cut(tool, slack) if cuts else base.fuse(tool, slack)


def _made(cuts, base, tool, first):
    result = _run(cuts, base, tool, first, False)
    if not base.Solids or not tool.Solids or copiesagain._winding(base):      # a surface, or a thread: its volume says nothing
        return result
    before, size = base.Volume, abs(tool.Volume)
    if _fits(cuts, before, size, result, 1e-3 * min(before, size) + 1e-6 * before):
        return result
    if cuts and not result.Solids and size > 0.999 * before and _covered(base, tool):
        return result                           # the whole part is cut away
    for slack, copies in TRIES[1:]:
        try:
            other = _run(cuts, base, tool, slack, copies)
        except Exception as error:
            App.Console.PrintLog("FreeCAD surejoin: %s\n" % error)
            continue
        if other.isValid() and _fits(cuts, before, size, other, 1e-3 * min(before, size) + 1e-6 * before):
            App.Console.PrintLog("FreeCAD surejoin: made again, tolerance %g\n" % slack)
            return other
    if not _fits(cuts, before, size, result, 0.01 * before):
        raise RuntimeError("FreeCAD could not %s. Try a slightly different size" %
                           ("cut this out of the part" if cuts else "join this to the part"))
    return result


def _fits(cuts, before, size, result, near):
    """Whether the volume of the result is possible."""
    if not result.Solids:
        return False
    after = result.Volume
    if cuts:
        return before - size - near <= after <= before + near
    return max(before, size) - near <= after <= before + size + near


def _covered(base, tool):
    """Whether the tool takes in the whole part."""
    try:
        inside = base.common(tool, 1e-6)
        return inside.Volume > 0.999 * base.Volume
    except Exception:
        return False
