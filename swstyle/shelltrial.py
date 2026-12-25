# SPDX-License-Identifier: LGPL-2.1-or-later
"""A Shell tried in a FreeCAD process of its own. Some single FreeCAD calls behind FreeWorks' Shell run for minutes (taking
many rounds off at once, sewing the wall behind a spline face), and nothing can stop them in this process: the Shell page
stood still, for a wall that mostly couldn't be made at all. Here the page goes on while the other process works, which can
be ended, and only a Shell that has been made there in time is made in the part. Setting ShellSeconds: how long it may
take (120; 0: everything in this process, as before)."""
import atexit
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time

import FreeCAD as App

SETTINGS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
CRASHED = "The shell could not be made: try a smaller thickness."
STOPPED = "The shell was not made. Change it, or click OK to try again."

JOB = "FW_SHELL_TRIAL"      # in the environment of the other process: its order
INNER = "inner.txt"         # in a trial's folder: the process it has started itself, its program and, on Windows, when it was started

_SCRIPT = r"""
import faulthandler, json, os, sys
job = json.load(open(os.environ["FW_SHELL_TRIAL"]))
nowhere = open(os.devnull, "w")
faulthandler.dump_traceback_later(job["seconds"] + 20, exit=True, file=nowhere)     # also inside a call that doesn't return
out = open(job["out"], "a")
def say(**words):
    out.write(json.dumps(words) + "\n"); out.flush(); os.fsync(out.fileno())
sys.path.insert(0, job["home"])
from swstyle import shelltrial
say(began=True)
say(**shelltrial.here(job))
os._exit(0)
"""


def limit():
    """Seconds for one Shell on the page; 0 = none, everything in this process."""
    try:
        return max(0, App.ParamGet(SETTINGS).GetInt("ShellSeconds", 120))
    except Exception:
        return 120


# --- what is asked, and what came out
_ANSWERS = []       # [(job, answer)], newest last; holds the shapes


def job(solid, removed, d1, multi, outward, sharp):
    """What a Shell is made from. The answer to it is one of
    {"made": seconds, "again": seconds it takes here, "steps": see multishell._long, "native": (join, intersection) or None},
    {"error": text}, {"cannot": True} (no other FreeCAD can be started). The first one has the Shell itself ("shape", "rounded")
    where the job has "hand": then it isn't made here once more (multishell.BY_FACE)."""
    return {"solid": solid, "removed": list(removed), "d1": float(d1), "multi": [(face, float(t)) for face, t in multi],
            "outward": bool(outward), "sharp": bool(sharp), "bare": None, "hand": False, "only": False, "quick": False,
            "loose": _loose(), "limit": limit()}


def _loose():
    from . import multishell
    return multishell.LOOSE[0]


def same(one, two):
    return (one["solid"].isSame(two["solid"]) and abs(one["d1"] - two["d1"]) < 1e-9
            and all(one[word] == two[word] for word in ("outward", "sharp", "quick", "loose", "limit"))
            and len(one["removed"]) == len(two["removed"]) and len(one["multi"]) == len(two["multi"])
            and all(a.isSame(b) for a, b in zip(one["removed"], two["removed"]))
            and all(a.isSame(b) and abs(t - u) < 1e-9 for (a, t), (b, u) in zip(one["multi"], two["multi"])))


def known(asked):
    return next((answer for old, answer in reversed(_ANSWERS) if same(old, asked)), None)


def remember(asked, answer):
    _ANSWERS.append((asked, answer))
    del _ANSWERS[:-6]


_GOING = []         # the trials that go on
_LEFT = []          # their folders that could not be deleted yet (on Windows while something still reads a file in there)


@atexit.register
def _end():
    for trial in list(_GOING):
        trial.stop()
    _tidy()


def _tidy(folder=None):
    folders, _LEFT[:] = _LEFT + ([folder] if folder else []), []
    for folder in folders:
        shutil.rmtree(folder, ignore_errors=True)
        if os.path.isdir(folder):
            _LEFT.append(folder)


def running(asked):
    return any(same(trial.job, asked) for trial in _GOING)


def forget(asked):
    _ANSWERS[:] = [entry for entry in _ANSWERS if not same(entry[0], asked)]


def _end_inner(folder):
    """A trial can start one more FreeCAD for a single call (native_there), which went on after its trial was ended."""
    try:
        with open(os.path.join(folder, INNER), encoding="utf-8") as handle:
            pid, exe, born = int(handle.readline()), handle.readline().strip(), handle.readline().strip()
    except (OSError, ValueError):
        return
    try:
        if os.name == "nt":
            _end_on_windows(pid, exe, born)
        else:
            shown = _started_as(pid)
            if folder in shown:         # (the number can belong to another program by now)
                os.kill(pid, signal.SIGKILL)
    except Exception as error:
        App.Console.PrintLog("FreeWorks shelltrial: %s\n" % error)


def _started_as(pid):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as handle:
            return os.fsdecode(handle.read())
    except OSError:             # (no /proc on a Mac)
        return subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True, text=True).stdout


def _born(handle):
    """When a process was started, as Windows counts it (100 ns steps). "" when Windows does not tell."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    times = [wintypes.FILETIME() for _ in range(4)]
    if not kernel.GetProcessTimes(handle, *map(ctypes.byref, times)):
        return ""
    return str(times[0].dwHighDateTime << 32 | times[0].dwLowDateTime)


def _end_on_windows(pid, exe, born):
    """Ends the process with this number only when it is the one that was noted: Windows gives a number again once its process has
    ended, also to another FreeCAD. While its handle is open here, it does not."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
    kernel.QueryFullProcessImageNameW.argtypes = wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    kernel.TerminateProcess.argtypes = wintypes.HANDLE, wintypes.UINT
    kernel.WaitForSingleObject.argtypes = wintypes.HANDLE, wintypes.DWORD
    kernel.CloseHandle.argtypes = wintypes.HANDLE,
    process = kernel.OpenProcess(0x0001 | 0x1000 | 0x00100000, False, pid)        # to end it, ask its name and wait for it
    if not process:
        return
    try:
        name, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        if born and _born(process) == born and kernel.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size)) \
                and os.path.basename(name.value).lower() == os.path.basename(exe).lower():
            kernel.TerminateProcess(process, 1)
            kernel.WaitForSingleObject(process, 5000)           # it holds the files of its folder until then
    finally:
        kernel.CloseHandle(process)


class Trial:
    def __init__(self, asked):
        self.job, self.seconds = asked, asked["limit"]
        self.folder = self.process = self.answer = self.inner = None
        self.began = time.monotonic()
        try:
            self._start()
            _GOING.append(self)
        except Exception as error:
            App.Console.PrintLog("FreeWorks shelltrial: %s\n" % error)
            self.stop()
            self.answer = {"cannot": True}

    def _start(self):
        from swfiles.named_fillet import hand_over
        from swfiles.rebuild_api import _freecad_cmd
        exe = _freecad_cmd()
        if exe is None:
            raise RuntimeError("no freecadcmd")
        # one inside a trial: its folder goes with the other's, and the first FreeCAD can end it (_end_inner)
        outer = os.path.dirname(os.environ.get(JOB, "")) or None
        self.folder = tempfile.mkdtemp(prefix="fw-shell-", dir=outer)
        at = lambda name: os.path.join(self.folder, name)
        solid = self.job["solid"]
        numbers = {}
        for number, face in enumerate(solid.Faces):
            numbers.setdefault(face.hashCode(), []).append((number, face))

        def number_of(face):
            return next(number for number, other in numbers[face.hashCode()] if other.isSame(face))
        hand_over(solid, at("solid.bin"))
        if self.job["bare"] is not None:
            hand_over(self.job["bare"], at("bare.bin"))
        settings = [entry[:3] for entry in App.ParamGet(SETTINGS).GetContents() or () if entry[0] in ("Boolean", "Integer", "Float")]
        with open(at("job.json"), "w") as handle:
            json.dump({"solid": at("solid.bin"), "bare": at("bare.bin") if self.job["bare"] is not None else None,
                       "removed": [number_of(face) for face in self.job["removed"]],
                       "multi": [(number_of(face), t) for face, t in self.job["multi"]], "d1": self.job["d1"],
                       "outward": self.job["outward"], "sharp": self.job["sharp"], "settings": settings,
                       "only": self.job["only"], "quick": self.job["quick"], "loose": self.job["loose"],
                       "hand": at("made.bin") if self.job["hand"] else None,
                       "seconds": self.seconds, "out": at("out.txt"),
                       "home": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}, handle)
        with open(at("trial.py"), "w") as handle:
            handle.write(_SCRIPT)
        open(at("out.txt"), "w").close()
        # settings of its own: it can't write the person's
        self.process = subprocess.Popen([exe, "-u", at("user.cfg"), "-s", at("system.cfg"), at("trial.py")],
                                        env=dict(os.environ, **{JOB: at("job.json")}), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if outer is not None:
            self.inner = os.path.join(outer, INNER)
            with open(self.inner, "w", encoding="utf-8") as handle:
                handle.write("%d\n%s\n%s\n" % (self.process.pid, exe, _born(int(self.process._handle)) if os.name == "nt" else ""))

    def poll(self):
        """The answer, or None while it goes on."""
        if self.answer is not None:
            return self.answer
        ended = self.process.poll() is not None
        with open(os.path.join(self.folder, "out.txt")) as handle:
            rows = [json.loads(line) for line in handle if line.endswith("\n")]
        if len(rows) > 1:
            self.answer = rows[1]
            if self.answer.pop("handed", False):
                self._take()
        elif ended:
            self.answer = {"error": CRASHED} if rows else {"cannot": True}
        elif time.monotonic() - self.began > self.seconds:
            self.answer = {"error": "The shell could not be made within %d seconds: try a smaller thickness, or other faces to "
                                    "remove." % self.seconds}
        if self.answer is not None:
            self.stop()
        return self.answer

    def _take(self):
        """The Shell that the other process made. Without it, it is made here."""
        import Part
        try:
            shape = Part.Shape()
            shape.importBinary(os.path.join(self.folder, "made.bin"))
            shape = shape.Solids[0]
            if abs(shape.Volume - self.answer["volume"]) <= 1e-9 * abs(self.answer["volume"]):
                self.answer["shape"] = shape
        except Exception as error:
            App.Console.PrintLog("FreeWorks shelltrial: %s\n" % error)

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while self.poll() is None and time.monotonic() < end:
            time.sleep(0.02)
        return self.answer

    def window(self, parent, title):
        """Waits with a small window, whose Cancel ends it. Nothing else can be clicked meanwhile."""
        if self.wait(1.0) is not None:
            return self.answer
        from PySide import QtCore, QtWidgets
        minutes = self.seconds / 60.0
        window = QtWidgets.QProgressDialog("Making the shell. This can take up to %s." % (
            "%d seconds" % self.seconds if minutes < 1.5 else "%g minutes" % round(minutes, 1)), "Cancel", 0, 0, parent)
        window.setObjectName("SWShellTrial")
        window.setWindowTitle(title)
        window.setWindowModality(QtCore.Qt.ApplicationModal)
        window.setMinimumDuration(0)
        window.show()
        try:
            while self.poll() is None:
                QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ExcludeSocketNotifiers, 50)
                if window.wasCanceled():
                    self.stop()
                    self.answer = {"error": STOPPED, "stopped": True}
                time.sleep(0.02)
        finally:
            window.close()
            window.deleteLater()
        return self.answer

    def stop(self):
        _GOING[:] = [trial for trial in _GOING if trial is not self]
        process, self.process = self.process, None
        folder, self.folder = self.folder, None
        try:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(5)
            if self.inner is not None:
                os.remove(self.inner)
                self.inner = None
        except Exception as error:
            App.Console.PrintLog("FreeWorks shelltrial: %s\n" % error)
        if folder:
            _end_inner(folder)
        _tidy(folder)


class Making:
    """While OK makes the Shell in this process: after a second a small window whose Cancel ends it, between two of its steps (one
    step can take ten seconds)."""

    def __init__(self, parent, title):
        self.parent, self.title = parent, title
        self.window = self.takes = None
        self.looking = self.ended = False
        self.began = self.last = time.monotonic()

    def __enter__(self):
        from . import multishell
        multishell.WATCH[0] = self
        return self

    def __exit__(self, *_error):
        from . import multishell
        multishell.WATCH[0] = None
        if self.window is not None:
            self.window.close()
            self.window.deleteLater()
            self.window = None

    def look(self):
        """True: end it."""
        now = time.monotonic()
        if self.ended or self.looking or now - self.began < 1.0 or now - self.last < 0.1:
            return self.ended
        from PySide import QtCore, QtWidgets
        self.looking = True
        try:
            if self.window is None:
                self.window = window = QtWidgets.QProgressDialog("", "Cancel", 0, 0, self.parent)
                window.setObjectName("SWShellTrial")
                window.setWindowTitle(self.title)
                window.setWindowModality(QtCore.Qt.ApplicationModal)
                window.setMinimumDuration(0)
                window.show()
            self.window.setLabelText("Making the shell." if not self.takes else
                                     "Making the shell. This takes about %d seconds." % max(round(self.takes), 1))
            for _again in range(3):         # to be shown, to be drawn, to take a click
                QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ExcludeSocketNotifiers, 50)
            self.ended = self.window.wasCanceled()
        finally:
            self.looking = False
            self.last = time.monotonic()
        return self.ended


def now(asked):
    """The answer to a job, waited for here: a plain rebuild has no page that could go on meanwhile."""
    from . import multishell
    trial = Trial(asked)
    try:
        while trial.poll() is None:
            time.sleep(0.03)
            if multishell.WATCH[0] is not None and multishell.WATCH[0].look():
                return {"error": STOPPED}
        remember(asked, trial.answer)
        return trial.answer
    finally:
        trial.stop()


def native_there(solid, removed, t, seconds=15):
    """The shell with sharp corners from FreeCAD's makeThickness in a process of its own, or None: for a wall with which that
    call may never come back (multishell._endless)."""
    from . import multishell
    asked = dict(job(solid, removed, t, [], False, True), hand=True, only=True)
    asked["limit"] = min(asked["limit"], seconds)
    trial = Trial(asked)
    try:
        while trial.poll() is None:
            time.sleep(0.05)
            multishell._tick()          # Cancel, or no time left
        return trial.answer.get("shape")
    finally:
        trial.stop()


def here(order):
    """The other process: makes the Shell and tells how."""
    from swfiles.named_fillet import TAKE_OVER
    from . import multishell
    space = {}
    exec(TAKE_OVER, space)
    group = App.ParamGet(SETTINGS)
    for kind, name, value in order["settings"]:
        {"Boolean": group.SetBool, "Integer": group.SetInt, "Float": group.SetFloat}[kind](name, value)
    solid = space["take_over"](order["solid"])
    faces = solid.Faces
    removed = [faces[number] for number in order["removed"]]
    multi = [(faces[number], t) for number, t in order["multi"]]
    began = time.monotonic()
    multishell.APART[0], multishell.QUICK[0], multishell.BY_FACE[0] = True, order["quick"], bool(order["hand"])
    multishell.LOOSE[0] = order["loose"]
    try:
        if order["only"]:
            out = multishell._native_once(solid, removed, order["d1"], False, False, multishell.SHARP)
            if out is None:
                return {"error": CRASHED}
            out.exportBinary(order["hand"])
            return {"handed": True, "volume": out.Volume, "rounded": False}
        if removed and not multi:
            way = multishell.native_way(solid, removed, order["d1"], order["outward"], order["sharp"])
            if way is not None and not (order["hand"] and multishell.SPENT[0] > multishell.HERE):    # (a slow one is handed over too)
                return {"made": time.monotonic() - began, "again": multishell.SPENT[0], "steps": [], "native": way}
        multishell.BARE[0] = space["take_over"](order["bare"]) if order["bare"] else None
        made = time.monotonic()
        multishell.start()
        out = multishell._any_shell(solid, removed, order["d1"], multi, order["outward"], order["sharp"])
        now = time.monotonic()
        answer = {"made": now - began, "again": now - made - multishell.LOST[0], "steps": multishell.STEPS, "native": None}
        if order["hand"]:
            out.exportBinary(order["hand"])
            answer.update(handed=True, volume=out.Volume, rounded=multishell.ROUNDED[0])
        return answer
    except multishell._Stop:        # quick: it would take long
        return {"error": CRASHED}
    except Exception as error:
        return {"error": str(error) or CRASHED}
