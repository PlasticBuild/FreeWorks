# SPDX-License-Identifier: LGPL-2.1-or-later
""







import json
import os
import subprocess
import sys
import tempfile
import time

import FreeCAD as App

from . import params, warn

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "swhelper.py")
_python = None          # cached: path, or "" when none was found


def on_windows():
    return sys.platform == "win32"


def solidworks_installed():
    ""
    if not on_windows():
        return False
    try:
        import winreg
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"SldWorks.Application\CLSID"))
        return True
    except OSError:
        return False


def use_solidworks():
    ""
    return params().GetBool("UseSolidWorks", True) and solidworks_installed()


def _flags():
    return 0x08000000 if on_windows() else 0      # CREATE_NO_WINDOW


def _can_drive(python):
    try:
        r = subprocess.run([python, "-I", "-c", "import win32com.client, pythoncom"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
                           creationflags=_flags())
        return r.returncode == 0
    except Exception:
        return False


def helper_env():
    ""
    return os.environ.get("FREEWORKS_HELPER_ENV") or os.path.join(App.getUserAppDataDir(), "FreeWorks",
                                                                   "swpython")


def _base_python():
    home = App.getHomePath()
    for p in (os.path.join(home, "bin", "python.exe"), os.path.join(home, "python.exe")):
        if os.path.isfile(p):
            return p
    return None


def candidates():
    out = []
    own = params().GetString("ComPython", "") or os.environ.get("FREEWORKS_COM_PYTHON", "")
    if own:
        out.append(own)
    out.append(os.path.join(helper_env(), "Scripts", "python.exe"))
    home = App.getHomePath()
    for p in (os.path.join(home, "bin", "python.exe"), os.path.join(home, "python.exe")):
        out.append(p)
    if os.path.basename(sys.executable).lower().startswith("python"):
        out.append(sys.executable)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        out.append(os.path.join(d, "python.exe"))
    seen, keep = set(), []
    for p in out:
        k = os.path.normcase(os.path.abspath(p))
        if k not in seen and os.path.isfile(p):
            seen.add(k)
            keep.append(p)
    return keep


def setup_helper_python(ask=True):
    ""

    base = _base_python()
    if base is None:
        return None
    if ask and App.GuiUp:
        from PySide import QtGui
        box = QtGui.QMessageBox.question(
            None, "FreeCAD",
            "To save SOLIDWORKS files through the other CAD program, FreeCAD needs a small helper "
            "(pywin32, about 10 MB, downloaded once from the Python Package Index).\n\nSet it up now?",
            QtGui.QMessageBox.Yes | QtGui.QMessageBox.No, QtGui.QMessageBox.Yes)
        if box != QtGui.QMessageBox.Yes:
            return None
    env = helper_env()
    python = os.path.join(env, "Scripts", "python.exe")
    try:
        if not os.path.isfile(python):
            os.makedirs(os.path.dirname(env), exist_ok=True)
            subprocess.run([base, "-I", "-m", "venv", env], check=True, timeout=600,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=_flags())
        r = subprocess.run([python, "-I", "-m", "pip", "install", "--disable-pip-version-check", "pywin32"],
                           timeout=900, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           creationflags=_flags())
        if r.returncode != 0:
            warn("setting up the CAD helper failed:\n%s" % r.stdout.decode(errors="replace")[-2000:])
            return None
    except Exception as exc:
        warn("setting up the helper failed: %s" % exc)
        return None
    return python if _can_drive(python) else None


def com_python():
    ""
    global _python
    if _python is None:
        own = params().GetString("ComPython", "") or os.environ.get("FREEWORKS_COM_PYTHON", "")
        known = _remembered()
        if known and (not own or os.path.normcase(own) == os.path.normcase(known)):       # found in an earlier session: checking it again can take half a minute (pywin32 import)
            _python = known
            return _python
        _python = next((p for p in candidates() if _can_drive(p)), "")
        if _python:
            _remember(_python)
        if not _python and on_windows() and solidworks_installed():
            _python = setup_helper_python() or ""
            if _python:
                _remember(_python)
        if not _python:
            warn("no Python with pywin32 found to drive the other CAD program; set one in Tools > Edit parameters > "
                 "Preferences > Mod > FreeWorks > SolidWorksFiles > ComPython, or run: python -m pip install pywin32")
    return _python or None


def _state_path():
    """A small file kept between sessions: FreeCADCmd (and a FreeCAD that does not exit cleanly) never writes
    user.cfg, so a parameter alone is not remembered."""
    return os.environ.get("FREEWORKS_SWAPP_STATE") or os.path.join(App.getUserAppDataDir(), "FreeWorks",
                                                                     "swapp-state.json")


def _state():
    try:
        with open(_state_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _keep(**values):
    data = _state()
    data.update(values)
    path = _state_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(path + ".tmp", path)
    except Exception:
        pass


def _remembered():
    """The python that drove the other CAD program in an earlier session, while it is still there."""
    try:
        path = params().GetString("ComPythonFound", "")
    except Exception:
        path = ""
    path = path or _state().get("python", "")
    return path if path and os.path.isfile(path) else ""


def _remember(path):
    try:
        params().SetString("ComPythonFound", path or "")
        save = getattr(App, "saveParameter", None)
        if save:
            save()
    except Exception:
        pass
    _keep(python=path or "")


def _forget(python):
    """A remembered python that could not run the helper: look again next time."""
    global _python
    if python and python == _remembered():
        _remember("")
        _python = None


class HelperError(RuntimeError):
    pass


# Reads made while a part opens. Each has a native fallback (the file's own history, the decoded shape), so a busy
# or stuck SolidWorks must not hold the open: these wait OpenReadTimeout seconds (60), and after one goes unanswered
# the next few minutes' opens do not ask at all. Saves keep the long wait, with Cancel.
OPEN_READS = ("tree", "export-step")
QUIET_AFTER_TIMEOUT = 300.
PROBE_WAIT = 20     # after an unanswered read (this session or an earlier one), until one is answered again
_busy_until = 0.


def open_read_timeout():
    try:
        return max(5, int(params().GetInt("OpenReadTimeout", 60)))
    except Exception:
        return 60


def run(command, args, label="Working with the other CAD program...", timeout=900):
    """Runs `swhelper.py command args...` and returns its JSON result. Shows a progress box
    with Cancel in the GUI. Raises HelperError with the helper's message on failure. An open read (OPEN_READS)
    waits open_read_timeout() at most, and is not tried while the other CAD program is known to be busy."""
    global _busy_until
    quick = command in OPEN_READS
    if quick:
        state = _state()
        if time.time() < max(_busy_until, float(state.get("busy_until", 0) or 0)):
            raise HelperError("it did not answer a moment ago and may be busy, so it was not asked again")
        timeout = min(timeout, open_read_timeout())
        if state.get("unanswered"):
            timeout = min(timeout, PROBE_WAIT)
    begun = time.time()
    python = com_python()       # the first call looks for a python with pywin32: that time counts too
    waited = time.time() - begun
    if quick:
        limit, timeout = timeout, max(1., timeout - (time.time() - begun))
    if not python:
        raise HelperError("No Python that can drive the other CAD program was found (pywin32 is needed).")
    fd, out = tempfile.mkstemp(prefix="fw-sw-", suffix=".json")
    os.close(fd)
    os.remove(out)
    cmd = [python, "-I", HELPER, command, out] + [str(a) for a in args]
    log = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, creationflags=_flags())
    cancelled = _wait(proc, label, timeout, quiet=quick)
    App.Console.PrintLog("FreeCAD swhelper %s: %.1f s (helper search %.1f s, limit %s)\n" % (
        command, time.time() - begun, waited, "%d s" % timeout if quick else "none"))
    log.seek(0)
    text = log.read()
    log.close()
    keep = os.environ.get("FW_HELPER_LOGS")     # tests: keep every helper's output
    if keep:
        try:
            os.makedirs(keep, exist_ok=True)
            name = "%s-%s.log" % (time.strftime("%H%M%S"), command)
            with open(os.path.join(keep, name), "w", encoding="utf-8") as fh:
                fh.write(text)
        except Exception:
            pass
    if cancelled == "timeout" and quick:
        _busy_until = time.time() + QUIET_AFTER_TIMEOUT
        _keep(busy_until=_busy_until, unanswered=True)      # the next session's opens do not wait the full minute
        raise HelperError("it did not answer within %d s and may be busy" % limit)
    if cancelled:
        raise HelperError("Cancelled.")
    result = None
    if os.path.exists(out):
        try:
            with open(out, encoding="utf-8") as fh:
                result = json.load(fh)
        finally:
            os.remove(out)
    if result is None and ("No module named" in text or "ImportError" in text):
        _forget(python)         # pywin32 gone from the remembered python
    if result is None or not result.get("ok"):
        why = (result or {}).get("error") or (text.strip().splitlines() or ["no answer from the other CAD program"])[-1]
        App.Console.PrintLog("FreeCAD swhelper %s:\n%s\n" % (command, text))
        raise HelperError(why)
    if quick and _state().get("unanswered"):
        _keep(busy_until=0, unanswered=False)
    return result


def _stop(proc):
    """Stop our own helper and anything it started: on Windows a venv's python.exe is a launcher that runs the real
    interpreter as its child, which proc.kill() alone would leave waiting on the other CAD program."""
    if on_windows():
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10, creationflags=_flags())
        except Exception:
            pass
    try:
        proc.kill()
        proc.wait(5)
    except Exception:
        pass


def _wait(proc, label, timeout, quiet=False):
    """Waits for the helper (our own helper process, never SolidWorks itself); True when the user cancelled,
    "timeout" when it timed out (quiet: the caller says so)."""
    start = time.time()
    dialog = None
    if App.GuiUp:
        from PySide import QtCore, QtGui
        import FreeCADGui as Gui
        from .import_wait import aside
        aside()
        dialog = QtGui.QProgressDialog(label, "Cancel", 0, 0, Gui.getMainWindow())
        dialog.setWindowTitle("SolidWorks")
        dialog.setWindowModality(QtCore.Qt.WindowModal)
        dialog.setMinimumDuration(400)
    try:
        while proc.poll() is None:
            if dialog is not None:
                from PySide import QtGui
                QtGui.QApplication.processEvents()
                if dialog.wasCanceled():
                    _stop(proc)
                    return True
            if time.time() - start > timeout:
                _stop(proc)
                if not quiet:
                    warn("The other CAD program did not answer within %d s" % timeout)
                return "timeout"
            time.sleep(0.05)
    finally:
        if dialog is not None:
            dialog.close()
    return False
