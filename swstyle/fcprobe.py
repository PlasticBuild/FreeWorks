# SPDX-License-Identifier: LGPL-2.1-or-later
"""Is a fault in FreeCAD's compiled part, which we work around, still there?

fcupdate.py compares FreeCAD's Python functions with the ones we tested. Compiled code can't be compared, so a fault is tried
out: once for each FreeCAD build that we have not tested ourselves, a minute after the start, in a separate FreeCAD without a
window, with an empty profile and new documents of its own (fcprobecases.py). It never touches the user's documents or
settings, and when a fault still closes FreeCAD, it closes that one. The answers are kept; the next start goes by them:
cured("redo") is True when the fault is gone, and what works round it stays off. Said in the Report view when they are in, and always in
Help > About.

Everything we work around stays on
- on a FreeCAD in fcupdate.TESTED, but for what CURED says about it: nothing is tried there at all,
- until all answers are in, and when a case gives no clear one: it has to come out as gone RUNS times out of RUNS,
- on a system where the case was not seen to find the fault in the FreeCAD that has it (SHOWN),
- outside Linux, when the fault may close the hidden FreeCAD (MAY_CLOSE): Windows writes a crash dump and an entry in its event log
  for each, and it can't be made quiet. Those cases are never tried there; only CURED can tell,
- when the hidden FreeCAD can't do what a window case needs (the case "window" fails).
A case may only be in FOLLOWED when it covers all that its workaround is for.

BASIS: what our code takes for granted about the compiled part, tried out in the same way. When FreeCAD does it another way now, our
results there may be wrong and nothing else would say so. That can't be switched off, so the user is told: in the Report view and in Help > About.
Mod/FreeWorks StepAsideForFreeCADUpdates (default on): the same switch as fcupdate.py."""
import glob
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time

import FreeCAD as App

from . import fcupdate

# case: (what we work around, needs the hidden window)
FOLLOWED = {
    "closelinks": ("closing a part whose drawing let go of it", False),
    "redo": ("Redo after an Undo that brought objects back", True),
    "leftcall": ("changing the workbench after an assembly was closed", True),
    "cosmetic": ("Undo of a drawing line, point or centerline that was removed", True),
    "unitkeep": ("the units of the document in front", True),
    "previewlock": ("a rebuild while a cut is open", True),     # (27.1 has this fault, 26.3 has not)
}
BASIS = {
    "sectionplace": ("where notes, marks and dimensions stand on section views", True),
    "detailplace": ("what detail views of a turned view show", True),
    "faceoffset": ("the end of a boss or cut with an Offset From Surface", False),
    "copynumbers": ("edges and faces picked on the copies of a Linear Pattern in two directions", False),
}
ALL = dict(FOLLOWED, **BASIS)
SHOWN = {"linux": tuple(ALL)}      # sys.platform: the cases that found their fault there, every time, in the FreeCAD that has it
MAY_CLOSE = ("closelinks", "redo", "leftcall", "cosmetic", "previewlock")     # their fault closes FreeCAD: tried on Linux only, whatever SHOWN says
# What we found ourselves, for the versions in fcupdate.TESTED: {"27.1.0": {"linux": ("cosmetic",)}}. The same fault can be gone on one system
# and still be there on another, so an answer counts for the system it was found on; "all" only when FreeCAD's source shows the cure.
CURED = {}
RUNS = 3
LIMIT = 90.0            # seconds for one hidden FreeCAD
WAIT = 60000            # ms after the start
STARTS = 3              # so many starts may begin this; then everything stays on for this build
KEPT, TRIES = "FaultProbe", "FaultProbeTries"
_now = []               # the cured cases, read once: a workaround does not change in the middle of a session
_run = []


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def build():
    """This very FreeCAD (two weekly builds have the same version number) and the cases there are for it."""
    return fcupdate.freecad_version() + "-" + hashlib.sha256("|".join(App.Version()[:6] + list(_cases())).encode("utf-8")).hexdigest()[:10]


def _cases():
    return tuple(c for c in ALL if c in SHOWN.get(sys.platform, ()) and _may_try(c))


def _may_try(case):
    return sys.platform == "linux" or case not in MAY_CLOSE


def _asked():
    """Is this a FreeCAD whose faults we have not looked at ourselves?"""
    return [int(x) for x in App.Version()[:2]] >= [26, 3] and fcupdate.freecad_version() not in fcupdate.TESTED and \
        _params().GetBool("StepAsideForFreeCADUpdates", True)


def _known():
    """The cured cases of a version we tested; none when the switch is off."""
    version = fcupdate.freecad_version()
    if version not in fcupdate.TESTED or not _params().GetBool("StepAsideForFreeCADUpdates", True):
        return ()
    found = CURED.get(version, {})
    return tuple(found.get("all", ())) + tuple(found.get(sys.platform, ()))


def answers():
    """The cured cases kept for this build (and those of BASIS that are another way now), None while there is no answer."""
    kept = _params().GetString(KEPT, "").split("|")
    return [c for c in kept[1].split(",") if c in ALL] if len(kept) == 2 and kept[0] == build() else None


def cured(case):
    """True when FreeCAD has cured this fault itself. Any doubt or error: False, and what works round it stays on."""
    if not _now:
        try:
            _now.append(frozenset((answers() or ()) if _asked() else _known()))
        except Exception as error:
            App.Console.PrintLog("FreeCAD fcprobe: %s\n" % error)
            _now.append(frozenset())
    return case in _now[0]


def report():
    """The lines for Help > About."""
    return _said([c for c in ALL if cured(c)], "are off")


def _said(cases, off):
    out, version = [], fcupdate.freecad_version()
    cures, others = [FOLLOWED[c][0] for c in cases if c in FOLLOWED], [BASIS[c][0] for c in cases if c in BASIS]
    if cures:
        out.append("FreeCAD %s has cured these faults itself, so our cures for them %s: %s." % (version, off, "; ".join(cures)))
    if others:
        out.append("FreeCAD %s does these things another way than the versions we know. Look at them closely, and look for a newer version of this "
                   "add-on: %s." % (version, "; ".join(others)))
    return out


# ---- trying them out --------------------------------------------------------------------------------

def _programs():
    """(FreeCAD without a window, FreeCAD), None for one that isn't there."""
    folder, found = os.path.join(App.getHomePath(), "bin"), []
    for names in (("freecadcmd.exe", "FreeCADCmd.exe", "freecadcmd", "FreeCADCmd"), ("freecad.exe", "FreeCAD.exe", "freecad", "FreeCAD")):
        found.append(next((p for p in (os.path.join(folder, n) for n in names) if os.path.isfile(p)), None))
    return found


def _hidden_window():
    """Qt's part for windows nobody sees is there. Without it Qt would put up a message box."""
    from PySide import QtCore
    info = QtCore.QLibraryInfo
    path = info.path if hasattr(info, "path") else info.location
    return bool(glob.glob(os.path.join(path(info.LibraryPath.PluginsPath), "platforms", "*qoffscreen*")))


def _clear(folder):
    """Takes a trial's folder away. FreeCAD leaves read-only copies in it, which Windows does not delete."""
    for path, _folders, files in os.walk(folder):
        for name in files:
            try:
                os.chmod(os.path.join(path, name), 0o600)
            except OSError:
                pass
    for _ in range(5):
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return
        time.sleep(.1)                          # Windows lets go of a closed program's files a moment later


def _clear_old():
    """What is left of a trial when FreeCAD itself was killed or crashed in the middle of it."""
    for folder in glob.glob(os.path.join(tempfile.gettempdir(), "fw-probe-*")):
        try:
            if time.time() - os.path.getmtime(folder) > 3600:
                _clear(folder)
        except OSError:
            pass


class Trial:
    """One case, tried once in a hidden FreeCAD."""

    def __init__(self, case, window, programs):
        if not _may_try(case):
            raise RuntimeError("%s is not tried on this system" % case)
        self.case, self.end, self.last = case, time.monotonic() + LIMIT, ""        # last: the case's last word
        self.folder = tempfile.mkdtemp(prefix="fw-probe-")
        self.out = os.path.join(self.folder, "answer.txt")
        script = os.path.join(self.folder, "case.FCMacro" if window else "case.py")
        shutil.copyfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fcprobecases.py"), script)
        sheet = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sheetformats", "ISO", "FW_ISO_A3_Landscape.svg")
        env = dict(os.environ, FW_PROBE=case, FW_PROBE_OUT=self.out, FW_PROBE_SHEET=sheet, FREECAD_USER_HOME=self.folder,
                   FREECAD_USER_DATA=self.folder, FREECAD_USER_TEMP=self.folder, QT_QPA_PLATFORM="offscreen",
                   MALLOC_PERTURB_="165")       # Linux: freed memory is overwritten, so a use of it shows at once
        kw = {"creationflags": 0x08000000 | 0x00004000} if os.name == "nt" else {}      # no console, low priority
        old = None
        if os.name == "nt":                     # and no box of Windows' about a program that closed: the child takes this over
            import ctypes
            old = ctypes.windll.kernel32.SetErrorMode(0x8003)
        try:
            self.process = subprocess.Popen([programs[1 if window else 0], script], env=env, cwd=self.folder, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        except Exception:
            _clear(self.folder)
            raise
        finally:
            if old is not None:
                ctypes.windll.kernel32.SetErrorMode(old)

    def answer(self):
        """None while it runs, then "gone", "there" (a wrong result), "closed" or "unknown"."""
        late = self.process.poll() is None
        if late and time.monotonic() < self.end:
            return None
        try:
            with open(self.out) as f:
                lines = f.read().split("\n")[:-1]
        except OSError:
            lines = []
        self.last = ("no end after %d s, last: " % LIMIT if late else "") + (lines[-1] if lines else "nothing written")
        self.stop()
        if late:
            return "unknown"
        return "unknown" if not lines else "closed" if lines[-1] == "start" else lines[-1] if lines[-1] in ("gone", "there") else "unknown"

    def stop(self):
        """Ends the hidden FreeCAD that was started here, if it still runs, and takes its folder away."""
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(10)
        _clear(self.folder)


class Run:
    """All cases, one hidden FreeCAD after the other. step() is called until it gives the cured cases."""

    def __init__(self, cases=None, runs=RUNS):
        self.programs = _programs()
        cases = list(_cases() if cases is None else cases)
        needs_window = [c for c in cases if ALL[c][1]]
        if needs_window and not (self.programs[1] and _hidden_window()):
            cases, needs_window = [c for c in cases if c not in needs_window], []
        if not self.programs[0]:
            cases = [c for c in cases if ALL[c][1]]
        self.todo = (["window"] if needs_window else []) + [c for c in cases for _ in range(runs)]
        self.cured, self.seen, self.trial = set(cases), {}, None

    def step(self):
        """None while there is something left to try, then the sorted list of cured cases."""
        if self.trial is None:
            if not self.todo:
                return sorted(self.cured)
            case = self.todo.pop(0)
            self.trial = Trial(case, case == "window" or ALL[case][1], self.programs)
            return None
        answer = self.trial.answer()
        if answer is None:
            return None
        case, last, self.trial = self.trial.case, self.trial.last, None
        seen = self.seen.setdefault(case, [])
        seen.append("unknown (%s)" % last if answer == "unknown" else answer)
        if answer == "unknown" and sum(a.startswith(answer) for a in seen) == 1:     # a busy computer: once more
            self.todo.insert(0, case)
            return None
        if answer != "gone":                    # one such answer is enough
            lost = {c for c in ALL if ALL[c][1]} if case == "window" else {case}
            self.cured -= lost
            self.todo = [c for c in self.todo if c not in lost]
        return None

    def stop(self):
        if self.trial is not None:
            self.trial.stop()
            self.trial = None
        self.todo = []


def _tick(run, timer):
    try:
        found = run.step()
        if found is None:
            return
        timer.stop()
        _params().SetString(KEPT, "%s|%s" % (build(), ",".join(found)))
        App.Console.PrintLog("FreeCAD fcprobe: %s\n" % run.seen)
        for line in _said(found, "stay off from the next start on"):
            App.Console.PrintMessage("FreeCAD update: %s\n" % line)
    except Exception as error:
        timer.stop()
        run.stop()
        App.Console.PrintLog("FreeCAD fcprobe: not tried out: %s\n" % error)


def _begin():
    from PySide import QtCore, QtWidgets
    try:
        tries = _params().GetString(TRIES, "").split("|")
        count = int(tries[1]) if len(tries) == 2 and tries[0] == build() else 0
        if count >= STARTS:
            return
        _params().SetString(TRIES, "%s|%d" % (build(), count + 1))
        App.Console.PrintMessage("FreeCAD update: FreeCAD %s is new here. For about a minute, a check in the background finds out which of our "
                                 "cures for FreeCAD's faults it still needs. This happens once.\n" % fcupdate.freecad_version())
        _clear_old()
        run, timer = Run(), QtCore.QTimer()
        timer.timeout.connect(lambda: _tick(run, timer))
        QtWidgets.QApplication.instance().aboutToQuit.connect(run.stop)
        _run[:] = [run, timer]
        timer.start(500)
    except Exception as error:
        App.Console.PrintLog("FreeCAD fcprobe: not begun: %s\n" % error)


def install():
    """At the start of FreeCAD. On a FreeCAD we tested, and on one that was looked at before, there is nothing to do."""
    if _run or os.environ.get("FW_PROBE") or not _cases() or not _asked() or answers() is not None:
        return
    from PySide import QtCore
    _run.append(None)
    QtCore.QTimer.singleShot(int(os.environ.get("FW_PROBE_WAIT", WAIT)), _begin)
