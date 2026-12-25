# SPDX-License-Identifier: LGPL-2.1-or-later
"""Booleans of two solids with a time limit. For two solids that nearly coincide OCC can need minutes, and nothing can
stop it in this process: Limitador de torque never got past its first Hole."""

import os
import shutil
import subprocess
import tempfile

import Part

__all__ = ["common", "cut", "joined"]

_SCRIPT = r"""
import os
import Part
folder = os.environ["FW_CUT_FOLDER"]
shape, tool = Part.Shape(), Part.Shape()
shape.importBrep(os.path.join(folder, "shape.brep"))
tool.importBrep(os.path.join(folder, "tool.brep"))
for name in os.environ["FW_CUT_WANTED"].split():
    getattr(shape, name)(*([tool], float(os.environ["FW_CUT_FUZZ"])) if "FW_CUT_FUZZ" in os.environ else (tool,)).exportBrep(os.path.join(folder, "part.brep"))
    os.replace(os.path.join(folder, "part.brep"), os.path.join(folder, name + ".brep"))
os._exit(0)
"""


def cut(shape, tool, wait):
    """shape.cut(tool) from a FreeCAD process of its own, or None when it takes more than wait seconds or fails."""
    made = _made(shape, tool, wait, "cut")
    return made and made[0]


def joined(shape, tool, wait):
    """(shape.fuse(tool), shape.cut(tool)) in the same way."""
    return _made(shape, tool, wait, "fuse", "cut")


def common(shape, tool, wait, fuzz=None):
    """shape.common(tool) in the same way, with this tolerance."""
    made = _made(shape, tool, wait, "common", more={} if fuzz is None else {"FW_CUT_FUZZ": repr(fuzz)})
    return made and made[0]


def _made(shape, tool, wait, *wanted, more=()):
    from .rebuild_api import _freecad_cmd

    exe = _freecad_cmd()
    if exe is None:
        return None
    folder = tempfile.mkdtemp(prefix="fw-cut-")
    try:
        shape.exportBrep(os.path.join(folder, "shape.brep"))
        tool.exportBrep(os.path.join(folder, "tool.brep"))
        script = os.path.join(folder, "cut.py")
        with open(script, "w") as handle:
            handle.write(_SCRIPT)
        process = subprocess.Popen([exe, script], env=dict(os.environ, FW_CUT_FOLDER=folder, FW_CUT_WANTED=" ".join(wanted), **dict(more)),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            process.wait(wait)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)
        results = []
        for name in wanted:
            made = os.path.join(folder, name + ".brep")
            if not os.path.isfile(made):
                return None
            results.append(Part.Shape())
            results[-1].importBrep(made)
        return tuple(results)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)
