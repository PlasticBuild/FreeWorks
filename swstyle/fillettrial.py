# SPDX-License-Identifier: LGPL-2.1-or-later
"""A second, invisible FreeCAD that tries a fillet or chamfer first, so that a fault of OpenCASCADE closes that one and not the person's.

Starting it takes half a second, so it stays and waits for the next fillet. It ends by itself when this FreeCAD is gone, or after
five minutes without work, and is started anew when needed.

On Windows a file that was just written can be held for a moment by another program, a virus scanner for one. Both sides try again
then: a question that got lost looked like "there is no second FreeCAD", and the fault came in this one.
"""
import json
import os
import tempfile
import time

_STEADY = r"""
def steady(act):
    import time
    for pause in (0.01, 0.03, 0.1, 0.3, 1.0, 0):
        try:
            return act()
        except OSError:
            if not pause:
                raise
            time.sleep(pause)
"""
exec(_STEADY)

_SCRIPT = r"""
import faulthandler, json, os, shutil, threading, time
if os.name == "nt":
    import ctypes
    ctypes.windll.kernel32.SetErrorMode(3)      # a crash ends it at once, without Windows' own notice
last = [time.monotonic()]
nowhere = open(os.devnull, "w")
def leave():
    shutil.rmtree(folder, ignore_errors=True)
    os._exit(0)
def watch():
    while True:
        time.sleep(20)
        if time.monotonic() - last[0] > 300:
            leave()
threading.Thread(target=watch, daemon=True).start()
import FreeCAD, Part
open(os.path.join(folder, "ready"), "w").close()
def taken(path):
    shape = take_over(path)
    if shape.isNull():
        raise OSError(path)
    return shape
def made(shape, job):
    start = time.monotonic()
    try:
        if isinstance(job["picks"][0], str) and not job["chamfer"]:
            out = shape.makeFillet(*job["sizes"], [shape.getElement(name) for name in job["picks"]])
        elif not job["chamfer"]:    # (edge, radius at its start, at its end): only Part's own feature takes them
            out = by_feature(shape, "Part::Fillet", Edges=rows(job["picks"]))
        else:
            out = chamfered(shape, job["picks"], job["sizes"])
            if not out.isNull() and wild(out, shape) and not out.isValid():
                return "slow"           # looking at it and drawing it can take minutes
        return "fail" if out.isNull() or not out.Faces else "made"
    except Exception as err:
        return "crash" if "ccess violation" in str(err) else "slow" if time.monotonic() - start > 1 else "fail"
def wild(out, shape):
    longest = [max([edge.Length for edge in s.Edges if not edge.Degenerated] or [0]) for s in (out, shape)]
    return longest[0] > 2 * longest[1] or abs(out.Volume - shape.Volume) > abs(shape.Volume)
def written(path, answer):
    with open(path + "x", "w") as handle:
        handle.write(answer)
    steady(lambda: os.replace(path + "x", path))
def rows(picks):
    return [(int(name[4:]), start, end) for name, start, end in picks]
def chamfered(shape, picks, sizes):
    if not isinstance(picks[0], str):
        return by_feature(shape, "Part::Chamfer", Edges=rows(picks))
    if len(sizes) < 3:
        return shape.makeChamfer(*sizes, [shape.getElement(name) for name in picks])
    kind, size, other, angle, flip = sizes
    return by_feature(shape, "PartDesign::Chamfer", picks, ChamferType=kind, Size=size, Size2=other, Angle=angle, FlipDirection=flip)
def by_feature(shape, kind, picks=None, **settings):
    doc = FreeCAD.newDocument()
    try:
        base, step = doc.addObject("Part::Feature", "Base"), doc.addObject(kind, "Step")
        base.Shape, step.Base = shape, (base, picks) if picks else base
        for name, value in settings.items():
            setattr(step, name, value)
        doc.recompute()
        if step.Shape.isNull() or not step.isValid():
            raise RuntimeError(step.getStatusString())
        return step.Shape.copy()
    finally:
        FreeCAD.closeDocument(doc.Name)
for line in open(0, encoding="ascii", closefd=False):
    job = json.loads(line)
    last[0] = time.monotonic()
    faulthandler.dump_traceback_later(2 * job["wait"], exit=True, file=nowhere)      # nobody waits for it any more
    try:
        shape = steady(lambda: taken(job["shape"]))
    except Exception:
        answer = "none"
    else:
        answer = made(shape, job)
        if answer == "fail" and os.name == "nt":        # there the same fault can end as a plain error: once more, twice
            answer = "crash" if "crash" in (made(shape, job), made(shape, job)) else "fail"
    written(job["out"], answer)
    if answer == "crash":       # Windows tells of it and goes on, with who knows what in its memory
        os._exit(0)
    faulthandler.cancel_dump_traceback_later()
    last[0] = time.monotonic()
leave()
"""

_other = None       # (the process, its folder)
_count = 0
lost = []           # why a question got no answer, for the checks


def _start():
    global _other
    import subprocess
    from swfiles import named_fillet, rebuild_api
    if os.environ.get("FW_FILLET_SANDBOX", "1") == "0":
        return None
    exe = rebuild_api._freecad_cmd()
    if exe is None:
        return None
    folder = tempfile.mkdtemp(prefix="fw-fillet-")
    script = os.path.join(folder, "fillet_try.py")
    with open(script, "w") as handle:
        handle.write("folder = %r\n" % folder + named_fillet.TAKE_OVER + _STEADY + _SCRIPT)
    process = subprocess.Popen([exe, script], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _other = process, folder
    return _other


def stop():
    """Ends the other FreeCAD, which this one had started."""
    global _other
    other, _other = _other, None
    if other is None:
        return
    import shutil
    process, folder = other
    try:
        process.stdin.close()
        if process.poll() is None:
            process.kill()
        process.wait(5)
    except Exception:
        pass
    shutil.rmtree(folder, ignore_errors=True)


def tried(shape, picks, sizes, wait, chamfer=False):
    """What the other FreeCAD made of makeFillet(*sizes) on these edges ("Edge5", ... or (name, radius at its start, at its end), ...),
    or of makeChamfer(*sizes), or of a Chamfer step (its type, two sizes, angle and side):
    True, False (refused), "crash" (it is gone, didn't come back in time, refused after more than a second, or the chamfer is broken and far
    larger than the part: once is enough) or None (there is no other FreeCAD, or the person stopped waiting for a file)."""
    for _again in (False, True):
        try:
            answer = _asked(shape, picks, sizes, wait, chamfer)
        except Exception as err:
            answer = "none"
            lost.append(repr(err))
        if answer != "none":
            return {"made": True, "fail": False, "slow": "crash"}.get(answer, answer)
        del lost[:-20]
        stop()
    return None


def _asked(shape, picks, sizes, wait, chamfer):
    """"made", "fail", "slow" (refused after a while), "crash", None, or "none" when the other FreeCAD could not read the solid."""
    global _count
    from swfiles import named_fillet
    from swfiles.import_wait import asked
    if _other is not None and _other[0].poll() is not None:
        stop()
    other = _other or _start()
    if other is None:
        return None
    process, folder = other
    _count += 1
    solid, out = (os.path.join(folder, "%s%d" % (what, _count)) for what in ("solid", "answer"))
    named_fillet.hand_over(shape, solid)
    job = {"shape": solid, "picks": list(picks), "sizes": list(sizes), "out": out, "wait": wait, "chamfer": chamfer}
    process.stdin.write((json.dumps(job) + "\n").encode("ascii"))
    process.stdin.flush()
    end, pause = time.monotonic() + wait, 0.002
    ready = os.path.join(folder, "ready")       # a slow disk can take many seconds to start it: that is not the fillet's fault
    up = os.path.exists(ready)
    if not up:
        end += 30
    while not os.path.exists(out):
        if not up and os.path.exists(ready):
            up, end = True, time.monotonic() + wait
        if process.poll() is not None and not os.path.exists(out):
            stop()
            return "crash"
        if time.monotonic() > end:
            stop()
            return "crash"
        if asked():
            stop()
            return None
        time.sleep(pause)
        pause = min(0.05, pause * 1.3)

    def read():
        with open(out) as handle:
            return handle.read()
    answer = steady(read)
    if answer == "crash":
        stop()
        return "crash"
    for path in (solid, out):
        try:
            os.remove(path)
        except OSError:
            pass
    if answer == "none":
        lost.append("the other FreeCAD could not read the solid")
    return answer
