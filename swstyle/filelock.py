"""fh163: SolidWorks' file in use. SolidWorks marks a file it has open (its ~$ file beside it), and a second
SolidWorks, or another person on the network, opening it gets it read-only, so two people never save over each
other's work. FreeCAD opened the same file twice in two windows with no word, and the last Save won.

Now each .FCStd opened or saved here gets a small hidden marker beside it (".~$<name>.lck": who has it, on which
computer, and when; refreshed every minute, removed when the document closes). A file whose marker belongs to
another FreeCAD that is still running opens read-only, and one box says who has it. A marker left by a FreeCAD
that crashed is taken over: its process is gone (this computer) or it was not refreshed for 5 minutes (another).

Save (Ctrl+S, Save All, the close prompt) also asks before writing over a file that was changed on disk after it
was opened here (by another program, or a FreeCAD without these markers): Yes writes over it, No keeps the file.

Tools > Options never shows this; it is on (User parameter:BaseApp/Preferences/Mod/SolidWorksStyle, FileLocks)."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import json
import os
import socket
import stat
import time

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

PARAM = "User parameter:BaseApp/Preferences/Mod/SolidWorksStyle"
STALE_S = 300            # a marker from another computer not refreshed for this long: its FreeCAD is gone
BEAT_MS = 60000
_HELD = {}               # document name -> marker path this FreeCAD wrote
_STAMP = {}              # document name -> (path, mtime_ns, size, device, file ID) of the file as opened or last saved here
_TELL = []               # (file, who) waiting for one box
_SESSION = os.urandom(16).hex()
_UNKNOWN = object()
_MAX_MARKER = 16384
_installed = []


def enabled():
    return App.ParamGet(PARAM).GetBool("FileLocks", True)


def is_marker(name):
    """A file-in-use marker's file name (left out of Pack and Go's zip)."""
    n = os.path.basename(name)
    return n.startswith(".~$") and n.lower().endswith(".lck")


def marker(path):
    d, b = os.path.split(os.path.abspath(path))
    return os.path.join(d, ".~$" + b + ".lck")


def _me():
    try:
        import getpass
        user = getpass.getuser()
    except Exception:
        user = os.environ.get("USERNAME") or os.environ.get("USER") or "?"
    return {"user": user, "host": socket.gethostname(), "pid": os.getpid()}


def _alive(pid):
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k.OpenProcess.restype = wintypes.HANDLE
            k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k.GetExitCodeProcess.restype = wintypes.BOOL
            k.CloseHandle.argtypes = [wintypes.HANDLE]
            k.CloseHandle.restype = wintypes.BOOL
            h = k.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return ctypes.get_last_error() != 87     # ERROR_INVALID_PARAMETER for a missing PID
            try:
                code = wintypes.DWORD()
                ok = k.GetExitCodeProcess(h, ctypes.byref(code))
                return not ok or code.value == 259       # unknown or STILL_ACTIVE
            finally:
                k.CloseHandle(h)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return True


def _plain_marker(m, stream=None):
    info = os.lstat(m)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_MARKER
            or getattr(info, "st_file_attributes", 0) & 0x400):  # Windows reparse point
        raise ValueError("Unexpected file at the lock path")
    if stream is not None and not os.path.samestat(info, os.fstat(stream.fileno())):
        raise ValueError("Lock file was replaced")
    return info


def _record(m, stream):
    """Recognize the existing marker format, including pre-session markers."""
    info = _plain_marker(m, stream)
    data = json.loads(stream.read(_MAX_MARKER + 1).decode("utf-8"))
    if not (isinstance(data, dict) and isinstance(data.get("host"), str) and data["host"]
            and isinstance(data.get("user"), str) and type(data.get("pid")) is int
            and 0 < data["pid"] <= 0xffffffff and type(data.get("time")) in (int, float)
            and 0 < data["time"] < 10**12 and isinstance(data.get("file"), str)
            and os.path.normcase(data["file"]) == os.path.normcase(os.path.basename(m)[3:-4])):
        raise ValueError("Unrecognized file at the lock path")
    return data, info


def _inspect(m):
    try:
        _plain_marker(m)
        with open(m, "rb") as stream:
            return _record(m, stream)
    except FileNotFoundError:
        return None, None
    except Exception:
        return _UNKNOWN, None


def read_marker(path):
    data, _ = _inspect(marker(path))
    return None if data is _UNKNOWN else data


def _ours(data):
    return (data.get("session") == _SESSION and data["pid"] == os.getpid()
            and data["host"].lower() == socket.gethostname().lower())


def _busy(data, info):
    if _ours(data):
        return False
    if data["host"].lower() == socket.gethostname().lower() and not _alive(data["pid"]):
        return False
    return time.time() - max(data["time"], info.st_mtime) < STALE_S


def held_by_other(path):
    """Treat an unknown occupant as a conflict. Never reuse it as a stale lock."""
    data, info = _inspect(marker(path))
    if data is _UNKNOWN:
        return _UNKNOWN
    return data if data is not None and _busy(data, info) else None


def _write(path):
    m = marker(path)
    data = dict(_me(), time=time.time(), file=os.path.basename(path), session=_SESSION)
    payload = json.dumps(data).encode("utf-8")
    begun = False
    try:
        if len(payload) > _MAX_MARKER:
            return None
        try:
            stream = open(m, "xb")
        except OSError:
            # Windows can report access denied for a hidden existing file.
            _plain_marker(m)
            # Never truncate on open. Check the actual file descriptor before
            # refreshing our marker or reclaiming a recognized stale one.
            with open(m, "r+b") as stream:
                previous, info = _record(m, stream)
                if _busy(previous, info):
                    return None
                if _plain_marker(m, stream).st_mtime_ns != info.st_mtime_ns:
                    return None
                begun = True
                stream.seek(0)
                stream.write(payload)
                stream.truncate()
            return m
        begun = True
        with stream:
            stream.write(payload)
            stream.flush()
            if os.name == "nt":
                import ctypes
                _plain_marker(m, stream)
                ctypes.windll.kernel32.SetFileAttributesW(m, 0x2)  # hide only our new marker
        return m
    except Exception as error:
        _fw_log("filelock.py:write", error)
        if begun:
            # The disk is full: half a marker of ours is nobody's, and the file would count as in use for good.
            try:
                os.remove(m)
            except OSError as fault:
                _fw_log("filelock.py:half a marker", fault)
        return None


def _remove(m):
    if not m:
        return
    try:
        data, info = _inspect(m)
        if data is None or data is _UNKNOWN or not _ours(data):
            return
        current = _plain_marker(m)
        if (os.path.samestat(info, current) and info.st_mtime_ns == current.st_mtime_ns
                and info.st_size == current.st_size):
            os.remove(m)
    except Exception as error:
        _fw_log("filelock.py:release", error)


def _stamp(path):
    try:
        st = os.stat(path)
        # A sync or restore can replace a model while preserving its size
        # and timestamp. Include the file identity in both the open-file
        # check and the recheck after the overwrite question.
        return (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size,
                st.st_dev, st.st_ino)
    except OSError:
        return None


def _read_only(doc):
    try:
        from . import filecmds
        return filecmds.is_read_only(doc)
    except Exception:
        return False


def take(doc):
    """Marks the document's file as open here (on open and after Save / Save As)."""
    path = getattr(doc, "FileName", "") or ""
    if not path.lower().endswith(".fcstd") or not os.path.isfile(path):
        return
    _STAMP[doc.Name] = _stamp(path)
    if not enabled() or _read_only(doc):
        return
    old = _HELD.get(doc.Name)
    if old and os.path.normcase(old) != os.path.normcase(marker(path)):
        _remove(old)            # Save As: the old file is no longer open here
        _HELD.pop(doc.Name, None)
    if held_by_other(path):
        return
    m = _write(path)
    if m:
        _HELD[doc.Name] = m


def release(name):
    _STAMP.pop(name, None)
    _remove(_HELD.pop(name, None))


def release_all():
    for name in list(_HELD):
        release(name)


def _beat():
    for name, m in list(_HELD.items()):
        doc = App.listDocuments().get(name)
        if doc is None:
            release(name)
            continue
        path = getattr(doc, "FileName", "") or ""
        if path and os.path.normcase(marker(path)) == os.path.normcase(m) and not held_by_other(path):
            _write(path)


def on_opened(doc):
    """restorehook: a file another running FreeCAD has open opens read-only and says who has it."""
    path = getattr(doc, "FileName", "") or ""
    if not path.lower().endswith(".fcstd") or not os.path.isfile(path):
        return
    other = held_by_other(path) if enabled() else None
    if other:
        try:
            from . import filecmds
            filecmds.set_read_only(doc, True)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s could not be made read-only: %s\n" % (doc.Label, error))
        _STAMP[doc.Name] = _stamp(path)
        _TELL.append((os.path.basename(path), other))
        if len(_TELL) == 1:
            QtCore.QTimer.singleShot(300, _tell)
        return
    take(doc)


def in_use_text(items):
    me = _me()
    lines = []
    for name, m in items:
        if m is _UNKNOWN:
            lines.append("The file lock for %s could not be verified." % name)
            continue
        if str(m.get("host", "")).lower() == me["host"].lower():
            who = "another FreeCAD window on this computer"
        else:
            who = "FreeCAD on %s (%s)" % (m.get("host", "?"), m.get("user", "?"))
        lines.append("%s is open in %s." % (name, who))
    if any(m is _UNKNOWN for _, m in items):
        return ("\n".join(lines) + "\n\nThese files opened read-only. Use File > Save As to keep a separate copy.")
    one = len(items) == 1
    return ("\n".join(lines) + "\n\n%s opened read-only, so that Save cannot write over the other copy's work. "
            "Close %s there and open %s again to change %s, or use File > Save As to keep a copy."
            % ("It was" if one else "They were", "it" if one else "them", "it" if one else "them", "it" if one else "them"))


def _tell():
    items = list(_TELL)
    del _TELL[:]
    if not items:
        return
    text = in_use_text(items)
    App.Console.PrintWarning("FreeCAD: %s\n" % text.replace("\n", " "))
    try:
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "File In Use", text)
    except Exception as _fw_err:
        _fw_log("filelock.py:tell", _fw_err)


def changed_on_disk(doc):
    """True when the document's file was written by someone else after it was opened or saved here."""
    path = getattr(doc, "FileName", "") or ""
    was = _STAMP.get(doc.Name)
    if not path or was is None or not os.path.isfile(path):
        return False
    now = _stamp(path)
    return bool(now) and now[0] == was[0] and now[1:] != was[1:]


def save_over_ok(doc):
    """Save: True to write the file; a file changed on disk after it was opened here asks first (default No)."""
    path = doc.FileName
    if enabled() and path and held_by_other(path):
        QtWidgets.QMessageBox.warning(
            Gui.getMainWindow(), "Save",
            "This file is in use or its lock could not be verified. Use Save As to keep a separate copy.")
        return False
    if not changed_on_disk(doc):
        return True
    before = _stamp(path)
    name = os.path.basename(path)
    text = ("%s was changed on disk after you opened it, by another program or another FreeCAD.\n\nSave over it "
            "with your version? No keeps the file as it is; File > Save As saves your version under a new name." % name)
    yes, no = QtWidgets.QMessageBox.Yes, QtWidgets.QMessageBox.No
    if QtWidgets.QMessageBox.question(Gui.getMainWindow(), "Save", text, yes | no, no) != yes:
        return False
    # The question can run callbacks. A new change requires a fresh decision.
    if (not any(d is doc for d in App.listDocuments().values()) or doc.FileName != path
            or before is None or _stamp(path) != before or (enabled() and held_by_other(path))):
        QtWidgets.QMessageBox.warning(
            Gui.getMainWindow(), "Save", "The file or its lock changed again. Review the file before saving.")
        return False
    return True


class _Observer:
    def slotFinishSaveDocument(self, doc, filename):
        try:
            if doc.FileName and os.path.normcase(os.path.abspath(filename)) == os.path.normcase(os.path.abspath(doc.FileName)):
                take(doc)       # a saved copy (Save as copy, recovery) is not the document's file
        except Exception as _fw_err:
            _fw_log("filelock.py:saved", _fw_err)

    def slotDeletedDocument(self, doc):
        try:
            release(doc.Name)
        except Exception as _fw_err:
            _fw_log("filelock.py:closed", _fw_err)


def install():
    if _installed:
        return
    obs = _Observer()
    App.addDocumentObserver(obs)
    from . import restorehook
    restorehook.on_restored(on_opened)
    t = QtCore.QTimer(Gui.getMainWindow())
    t.timeout.connect(_beat)
    t.start(BEAT_MS)
    import atexit
    atexit.register(release_all)
    try:
        QtWidgets.QApplication.instance().aboutToQuit.connect(release_all)
    except Exception as _fw_err:
        _fw_log("filelock.py:quit", _fw_err)
    _installed.extend([obs, t])
