# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which of the edges a file names for a Fillet OCC can round together, tried in a FreeCAD process of its own: OCC can
crash on a set of edges, and no Python code can catch that."""

import json
import os
import shutil
import subprocess
import tempfile
import time

__all__ = ["groups", "best", "hand_over", "TAKE_OVER"]

TAKE_OVER = r"""
def take_over(path):
    import Part
    shape = Part.Shape()
    with open(path, "rb") as file:
        exact = b"Open CASCADE Topology" in file.read(64)
    (shape.importBinary if exact else shape.importBrep)(path)
    return shape
"""

_SCRIPT = TAKE_OVER + r"""
import json, os, random, time
job = json.load(open(os.environ["FW_FILLET_JOB"]))
out = open(job["out"], "a")
def say(*words):
    out.write(json.dumps(words) + "\n"); out.flush(); os.fsync(out.fileno())
import FreeCAD, Part
# made by the feature itself: OCC can round the same edges in one order and not in another, and PartDesign::Fillet hands
# them over in an order of its own (Model mania 2003 Fillet2: 31 edges that Part's makeFillet took failed in the part)
doc = FreeCAD.newDocument("Trial")
body, solid = doc.addObject("PartDesign::Body", "Body"), doc.addObject("Part::Feature", "Solid")
body.BaseFeature = solid
fillet = None
def fresh():
    global shape, fillet
    shape = take_over(job["brep"])
    if fillet is not None:
        body.removeObject(fillet)
        doc.removeObject(fillet.Name)
    solid.Shape = shape
    doc.recompute()
    fillet = body.newObject("PartDesign::Fillet", "Fillet")
    fillet.Refine = False
fresh()
def round_off(radius, names):
    fillet.Base = (body.Group[0], names)
    fillet.Radius = radius
    fillet.recompute()
    if not fillet.isValid():
        raise ValueError(fillet.getStatusString())
    return fillet.Shape
def holds(radius, names):
    global sliver, torn, gap
    torn = False
    if [radius, names] in job["crashed"]:
        return False
    say("try", radius, names)
    try:
        made = round_off(radius, names)
        # a "valid" fillet can be garbage: it changes the volume by less than half the part (see _FILLET_TRIAL_SCRIPT)
        good = (not made.isNull() and len(made.Solids) == len(shape.Solids)
                and abs(made.Volume - shape.Volume) < 0.5 * abs(shape.Volume))
        if good and not made.isValid():
            good, torn = False, True
        gap = made.getTolerance(1, Part.Vertex)
        if gap > radius:
            good = False    # so wide that every later boolean fails (Model mania 2003 Fillet2: 1,400,000 km)
        sliver = good and any(edge.Length < gap for edge in made.Edges)
    except Exception:
        good = False
    if not good:
        # OCC writes a failed fillet's curves and tolerances into the solid below too, and nothing holds on that any
        # more (model mania 2024 Fillet5: R2 fails, and R1.9999998, which works, failed after it)
        fresh()
    say("done")
    return good
def search():
    every, spare = [name for group in job["groups"] for name in group], None
    began, any_torn = time.monotonic(), False
    for radius in job["radii"]:
        for names in (every, every[::-1]) if radius == job["radii"][0] else (every,):
            if holds(radius, names):
                # what a little less radius leaves beside the round has to be a real edge, or later cuts fail on it
                # (short bolt_plunger Cut-Extrude3), see rebuild_api._ease_no_sliver
                if radius == job["radii"][0] or not sliver:
                    return radius, names
                spare = spare or (radius, names)
            any_torn = any_torn or torn
        # rounded all along, but a face came out torn: that depends on the order, and in one of a few others it is
        # whole (AX132 C Fillet1, 90 edges: in 3 of 12)
        for seed in range(job["orders"] if any_torn and radius == job["radii"][0] else 0):
            if time.monotonic() - began > job["wait"] / 3:
                break           # the rest of the time is for less radius and fewer edges
            names = random.Random(seed).sample(every, len(every))
            # not when OCC only bridges the torn place: saddle Fillet1 is "valid" in 4 of 12 orders with a gap of 1.2 mm at
            # R5.08, and its next boolean takes minutes. The good ones of AX132 C have 0.003 and 0.017 at R2
            if holds(radius, names) and gap < 0.02 * radius:
                return radius, names
    if spare:
        return spare
    best = job["radii"][0], []
    if job["whole"]:
        return best
    for radius in job["radii"]:
        kept = []
        for group in job["groups"]:
            if holds(radius, kept + group):
                kept = kept + group
            elif len(group) > 1:
                for name in group:
                    if holds(radius, kept + [name]):
                        kept = kept + [name]
            if len(kept) > len(best[1]):
                best = radius, kept
                say("kept", *best)
        if best[0] != radius:       # a little less radius did not help
            break
    return best
say("best", *search())
os._exit(0)
"""


ORDERS = 12     # as many other orders of the edges are tried at most


def hand_over(shape, path):
    """Write the solid for the other process as it is. The text form rounds its numbers, and OCC can round the edges of
    that solid in an order in which it fails on the real one (AX132 C Fillet1). FW_EXACT_TRIAL=0: the text form."""
    if os.environ.get("FW_EXACT_TRIAL") == "0":
        shape.exportBrep(path)
    else:
        shape.exportBinary(path)


def groups(shape, names):
    """The edges in groups that hang together at their ends, in the order they are given."""
    edges = {name: shape.getElement(name) for name in names}
    left, out = list(names), []
    while left:
        group, at = [left.pop(0)], 0
        while at < len(group):
            ends = edges[group[at]].Vertexes
            for name in [n for n in left if any(v.isSame(w) for v in ends for w in edges[n].Vertexes)]:
                left.remove(name)
                group.append(name)
            at += 1
        out.append(group)
    return out


def best(shape, radii, names, wait, whole=False):
    """(radius, edges): all the edges with the first of radii that takes them, or as many as possible with one of them
    (whole: or none). The edges are in the order in which OCC can round them.
    None when it can't be tried: no FreeCAD to run, or more than wait seconds."""
    from .import_wait import asked
    from .rebuild_api import _freecad_cmd

    exe = _freecad_cmd()
    if exe is None:
        return None
    folder = tempfile.mkdtemp(prefix="fw-fillet-")
    try:
        job = {"brep": os.path.join(folder, "base.brep"), "out": os.path.join(folder, "out.txt"),
               "radii": list(radii), "groups": groups(shape, names), "crashed": [], "whole": whole, "wait": wait,
               "orders": 0 if os.environ.get("FW_EXACT_TRIAL") == "0" else ORDERS}
        hand_over(shape, job["brep"])
        script, order = os.path.join(folder, "fillet.py"), os.path.join(folder, "job.json")
        with open(script, "w") as handle:
            handle.write(_SCRIPT)
        end = time.monotonic() + wait
        for _run in range(1 + len(names)):
            open(job["out"], "w").close()
            with open(order, "w") as handle:
                json.dump(job, handle)
            process = subprocess.Popen([exe, script], env=dict(os.environ, FW_FILLET_JOB=order),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            while process.poll() is None and time.monotonic() < end:
                time.sleep(0.02)
                if asked():
                    end = 0.0
            with open(job["out"]) as handle:
                rows = [json.loads(line) for line in handle if line.endswith("\n")]
            if rows and rows[-1][0] == "best":
                return rows[-1][1], rows[-1][2]
            if process.poll() is None:          # out of time: what held so far is used
                process.kill()
                process.wait(5)
                kept = [row for row in rows if row[0] == "kept" and row[2]]
                return (kept[-1][1], kept[-1][2]) if kept else None
            if not rows or rows[-1][0] != "try":
                return None
            job["crashed"].append(rows[-1][1:])
        return None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)
