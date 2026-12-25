# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which Shells FreeCAD can make of a solid, tried in a FreeCAD process of its own with a time limit. OCC doesn't come back
from some of them (Model mania 2006, 4 mm outward from its bottom face: more than four minutes), and nothing can stop it in
this process: the part would never open."""

import json
import os
import shutil
import subprocess
import tempfile
import time

from .named_fillet import TAKE_OVER, hand_over

__all__ = ["holding"]

_SCRIPT = TAKE_OVER + r"""
import json, os
job = json.load(open(os.environ["FW_SHELL_JOB"]))
out = open(job["out"], "a")
def say(*words):
    out.write(json.dumps(words) + "\n"); out.flush(); os.fsync(out.fileno())
import FreeCAD
doc = FreeCAD.newDocument("Trial")
body, solid = doc.addObject("PartDesign::Body", "Body"), doc.addObject("Part::Feature", "Solid")
body.BaseFeature = solid
solid.Shape = take_over(job["brep"])
doc.recompute()
for number in job["todo"]:
    inward, join, faces, across = job["ways"][number]
    say("try", number)
    try:
        shell = body.newObject("PartDesign::Thickness", "Shell")
        shell.Base, shell.Value, shell.Reversed, shell.Join = (body.Group[0], faces), job["thickness"], inward, join
        if across is not None and "Intersection" in shell.PropertiesList:
            shell.Intersection = across
        shell.recompute()
        good = shell.isValid() and not shell.Shape.isNull()
    except Exception:
        good = False
    say("done", number, good)
    body.removeObject(shell)
    doc.removeObject(shell.Name)
os._exit(0)
"""

EACH = 20.0     # seconds for one Shell


def holding(shape, thickness, ways, wait):
    """(those of ways that FreeCAD made, those from which it did not come back or that ended it), each way as (inward, join,
    names of the open faces[, Intersection]). What is not tried within wait seconds is in neither.
    None: it can't be tried."""
    from .import_wait import asked
    from .rebuild_api import _freecad_cmd

    exe = _freecad_cmd()
    if exe is None:
        return None
    folder = tempfile.mkdtemp(prefix="fw-shell-")
    process = None
    try:
        job = {"brep": os.path.join(folder, "base.brep"), "out": os.path.join(folder, "out.txt"), "thickness": thickness,
               "ways": [[bool(way[0]), way[1], list(way[2]), way[3] if len(way) > 3 else None] for way in ways],
               "todo": list(range(len(ways)))}
        hand_over(shape, job["brep"])
        script, order = os.path.join(folder, "shell.py"), os.path.join(folder, "job.json")
        with open(script, "w") as handle:
            handle.write(_SCRIPT)
        made, lost, end = [], [], time.monotonic() + wait
        while job["todo"] and time.monotonic() < end:
            open(job["out"], "w").close()
            with open(order, "w") as handle:
                json.dump(job, handle)
            process = subprocess.Popen([exe, script], env=dict(os.environ, FW_SHELL_JOB=order), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            rows, since = [], time.monotonic()
            # the start of FreeCAD, slow on a busy PC, only counts for the whole time
            while process.poll() is None and time.monotonic() < (min(end, since + EACH) if rows else end):
                time.sleep(0.02)
                if asked():
                    end = 0.0
                with open(job["out"]) as handle:
                    now = [json.loads(line) for line in handle if line.endswith("\n")]
                if len(now) > len(rows):
                    rows, since = now, time.monotonic()
            if process.poll() is None:
                process.kill()
                process.wait(5)
            with open(job["out"]) as handle:
                rows = [json.loads(line) for line in handle if line.endswith("\n")]
            if not rows:
                if not made and not lost:
                    return None         # it never got to the first one, which says nothing about the Shell
                break
            made += [row[1] for row in rows if row[0] == "done" and row[2]]
            if rows[-1][0] == "try":
                lost.append(rows[-1][1])
            job["todo"] = [number for number in job["todo"] if number > rows[-1][1]]
        return [ways[number] for number in made], [ways[number] for number in lost]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    finally:
        if process is not None and process.poll() is None:
            process.kill()
        shutil.rmtree(folder, ignore_errors=True)
