# SPDX-License-Identifier: LGPL-2.1-or-later
"""One FreeCAD call tried in a FreeCAD process of its own before it is made here. FreeCAD's offset of several faces into a solid
(behind Thicken) never comes back from some surfaces, a slot's wall and floor by 1 mm for one, nor does its Draft from some round
walls that cross (draftwait.py), and nothing can stop it in this process: the work not saved was lost. comes_back() asks another
process first, which is ended when its time is up. The call is then made here as always, so the shape and the names of its faces
are what they were. Setting AsideSeconds (20; 0: no trial)."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time

import FreeCAD as App

SETTINGS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
INSIDE = "FW_ASIDE_JOB"         # set in the other process: nothing is tried first there
_KEPT = 200
_answers = {}                   # the shape and the call by their measures -> whether it came back

_SCRIPT = r"""
import faulthandler, json, os
job = json.load(open(os.environ["FW_ASIDE_JOB"]))
faulthandler.dump_traceback_later(job["seconds"] + 10, exit=True, file=open(os.devnull, "w"))     # should FreeCAD be gone
import FreeCAD, Part
def say(word):
    with open(job["out"], "a") as out:
        out.write(word + "\n")
shape = Part.Shape()
shape.importBinary(job["shape"])
def draft(faces, neutral, angle, back):
    doc = FreeCAD.newDocument("Aside")
    base, body = doc.addObject("Part::Feature", "Base"), doc.addObject("PartDesign::Body", "Body")
    base.Shape = shape
    body.BaseFeature = base
    doc.recompute()
    first, = body.Group
    feature = body.newObject("PartDesign::Draft", "Draft")
    if isinstance(neutral[0], str):
        feature.NeutralPlane = (first, neutral)
    else:
        plane = body.newObject("PartDesign::Plane", "Plane")
        plane.MapMode = "Deactivated"
        plane.Placement = FreeCAD.Placement(*(FreeCAD.Vector(*neutral[0]), FreeCAD.Rotation(*neutral[1])))
        feature.NeutralPlane = (plane, [""])
    feature.Base = (first, faces)
    feature.Angle, feature.Reversed = angle, back
    doc.recompute()
    if not feature.isValid() or not feature.Shape.isValid():
        say("bad")
say("began")
try:
    if job["call"] == "draft":
        draft(*job["with"])
    elif job["call"] == "makeThickness":
        faces, *how = job["with"]
        shape.makeThickness([shape.Faces[i] for i in faces], *how)
    elif job["call"] == "fuse":
        first, *others = shape.Faces
        first.fuse(others, *job["with"])
    else:
        getattr(shape, job["call"])(*job["with"])
except Exception:
    pass
say("back")
os._exit(0)
"""


def seconds():
    try:
        return max(0, App.ParamGet(SETTINGS).GetInt("AsideSeconds", 20))
    except Exception:
        return 20


def _log(error):
    App.Console.PrintLog("FreeWorks aside: %s\n" % error)


def _key(shape, call, given):
    """The call by its measures: the file of a shape changes when FreeCAD has worked with it."""
    measures = [tuple(round(x, 7) for x in v.Point) for v in shape.Vertexes] + [round(e.Length, 7) for e in shape.Edges]
    measures += [(type(f.Surface).__name__, f.Orientation, round(f.Area, 7)) for f in shape.Faces]
    return hashlib.sha256(repr((measures, call, given)).encode()).hexdigest()


def comes_back(shape, call, *given, least=None, most=1):
    """False when shape.call(*given) takes longer than its time (least: a shorter one; most: so many times as long), or ends
    FreeCAD. True when it returns or fails, and when no other FreeCAD can be started. The faces of "makeThickness" are given by their places in shape.Faces.
    "fuse": of the faces of a compound with one another.
    call "draft": a PartDesign Draft of (its faces, its neutral plane, angle, reversed); "bad" when FreeCAD refuses that one or makes a broken solid."""
    limit = seconds() * most if least is None else min(seconds(), least)
    if not limit or INSIDE in os.environ or "FW_SHELL_TRIAL" in os.environ:
        return True
    folder = process = None
    try:
        key = _key(shape, call, given)
        if key in _answers:
            return _answers[key]
        from swfiles.rebuild_api import _freecad_cmd
        exe = _freecad_cmd()
        if exe is None:
            return True
        folder = tempfile.mkdtemp(prefix="fw-aside-")
        at = lambda name: os.path.join(folder, name)
        shape.exportBinary(at("shape.bin"))
        with open(at("job.json"), "w") as handle:
            json.dump({"shape": at("shape.bin"), "call": call, "with": given, "seconds": limit, "out": at("out.txt")}, handle)
        with open(at("aside.py"), "w") as handle:
            handle.write(_SCRIPT)
        open(at("out.txt"), "w").close()
        # settings of its own: it can't write the person's
        process = subprocess.Popen([exe, "-u", at("user.cfg"), "-s", at("system.cfg"), at("aside.py")],
                                   env=dict(os.environ, **{INSIDE: at("job.json")}), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        end = time.monotonic() + limit + 10         # (it starts first: the time counts from there)
        began, over = False, False
        while not over:
            over = process.poll() is not None or time.monotonic() > end
            with open(at("out.txt")) as handle:
                said = handle.read().split()
            if "back" in said:
                break
            if said and not began:
                began, end = True, time.monotonic() + limit
            time.sleep(0.02)
        if not said:
            return True             # it never got as far as the call
        while len(_answers) >= _KEPT:
            _answers.pop(next(iter(_answers)))
        back = "back" in said and ("bad" if "bad" in said else True)
        if back or least is None:
            _answers[key] = back
        return back
    except Exception as error:
        _log(error)
        return True
    finally:
        try:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(5)
        except Exception as error:
            _log(error)
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
