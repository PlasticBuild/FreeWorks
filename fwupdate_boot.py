# SPDX-License-Identifier: LGPL-2.1-or-later
"""Start-up half of the add-on's self-update. Standard library only: Init.py runs it before anything else of the
add-on is loaded, and before the GUI.

    recover_if_broken()  an update whose GUI start failed twice in a row is undone by itself (and said so)
    apply_pending()      a staged update (or rollback) replaces this folder; any failure puts the old files back
    gui_starting() / gui_started()   InitGui marks each GUI start, so a broken update can be told from a good one

Everything is kept outside the add-on folder, in <FreeCAD user data>/FreeWorks-updates/:
    staged/ + pending.json          the next copy, moved in at the next start (pending.json is written last)
    previous/tree + previous.json   the copy in use before the last update: Go Back puts it back
    backup-now/ + applying.json     only while an update is being put in place (or could not be undone yet)
    discard-*                       folders set aside, deleted in the background once FreeCAD is up
    installed.json  last.json  trial.json

Never touched in the add-on folder: .git (an Addon Manager git clone is updated by the Addon Manager),
ADDON_DISABLED (the Addon Manager's off switch) and __pycache__.
"""
import errno
import json
import os
import re
import shutil
import time

ADDON_DIR = os.path.dirname(os.path.abspath(__file__))
# checked-hash bytecode (make_pycache.py) travels with the copy: Python re-validates it against the source,
# so a stale one is recompiled, never run, and another Python version ignores it
_IGNORE = shutil.ignore_patterns("*.lck", ".git", "ADDON_DISABLED")
KEEP = (".git", "ADDON_DISABLED", "__pycache__")     # updater053: never removed or replaced in the add-on folder
FAILED_STARTS = 2                                    # GUI starts that never finished before an update is undone


def long_path(path):
    """Windows: the extended-length form, so paths past 260 characters work (the release holds files 160+ characters deep
    below the add-on folder, and the staging folders sit deeper than Mod/FreeWorks). Elsewhere: unchanged."""
    if os.name != "nt" or not path:
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def updates_dir():
    test = os.environ.get("FREEWORKS_UPDATES_DIR", "")      # isolated test runs only
    if test:
        return test
    try:
        import FreeCAD
        base = FreeCAD.getUserAppDataDir()
    except Exception:
        base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "FreeCAD")
    return os.path.join(base, "FreeWorks-updates")


def _read(name, default=None):
    try:
        with open(os.path.join(long_path(updates_dir()), name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(name, data):
    d = long_path(updates_dir())
    os.makedirs(d, exist_ok=True)
    temp = os.path.join(d, name + ".new")
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(temp, os.path.join(d, name))


def _remove(name):
    try:
        os.remove(os.path.join(long_path(updates_dir()), name))
    except OSError:
        pass


# ------------------------------------------------------------------ versions
def _package_field(field, folder=None):
    try:
        with open(os.path.join(folder or ADDON_DIR, "package.xml"), encoding="utf-8") as f:
            m = re.search(r"<%s>\s*([^<]+?)\s*</%s>" % (field, field), f.read())
        return m.group(1) if m else ""
    except OSError:
        return ""


def package_version(folder=None):
    return _package_field("version", folder)


def package_name(folder=None):
    return _package_field("name", folder)


_STAGES = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2, "pre": 3, "preview": 3, "rc": 3}


def parse_version(text):
    """'v0.5.3' -> ((0, 5, 3), (9, 0)); '0.5.3-rc2' -> ((0, 5, 3), (3, 2)). A plain release sorts after its
    pre-releases (dev < alpha < beta < rc < release). None when text holds no version number."""
    m = re.match(r"^\s*[vV]?(\d+(?:\.\d+)*)(?:[-_.+ ]?([A-Za-z]+)[-_.]?(\d*))?", text or "")
    if not m:
        return None
    nums = [int(n) for n in m.group(1).split(".")]
    while len(nums) < 3:
        nums.append(0)
    stage = (m.group(2) or "").lower()
    rank = (9, 0) if not stage else (_STAGES.get(stage, 0), int(m.group(3) or 0))
    return tuple(nums), rank


def compare_versions(a, b):
    """-1, 0 or 1 like a <=> b; None when either one is not a version number."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return None
    return (pa > pb) - (pa < pb)


def installed_tag():
    """The version in use. package.xml wins (a copy put in by hand is seen as it is); installed.json only fills
    in when package.xml has none."""
    return package_version() or (_read("installed.json", {}) or {}).get("tag", "")


def previous_tag():
    """The tag a rollback would go back to, or '' when there is no earlier copy."""
    if os.path.isfile(os.path.join(long_path(updates_dir()), "previous", "tree", "InitGui.py")):
        return (_read("previous.json", {}) or {}).get("tag", "") or "previous"
    return ""


def addon_root(folder):
    """The folder inside an unpacked archive that holds the add-on (the one with InitGui.py)."""
    if os.path.isfile(os.path.join(folder, "InitGui.py")):
        return folder
    for here, dirs, files in os.walk(folder):
        if "InitGui.py" in files and "swstyle" in dirs:
            return here
        if here[len(folder):].count(os.sep) >= 3:
            dirs[:] = []
    return None


def install_kind(folder=None):
    """'git' for an Addon Manager git clone (updated in the Addon Manager), else 'files' (an Addon Manager zip,
    install-freeworks.ps1 or a copy put in by hand: this updater replaces the files)."""
    return "git" if os.path.exists(os.path.join(folder or ADDON_DIR, ".git")) else "files"


# ------------------------------------------------------------------ moving (r5)
# r5: an update is put in place by MOVING folders (a rename on the same drive), not by copying them. Copying the
# whole add-on twice at start-up took more than 5 minutes on a slow drive (PC run 12-17), with no window on screen.
BOOT = ("Init.py", "fwupdate_boot.py")    # r3: never moved away, and copied last, so an update that stops half way
                                          # still leaves the start-up code that finishes the restore (M1)


def _cross_drive(error):
    return getattr(error, "winerror", None) == 17 or error.errno == errno.EXDEV


def _move(src, dst):
    """Moves one file or folder to dst (which must not exist): a rename, instant on the same drive. A virus scanner
    or indexer may hold a file for a moment, so a refused rename is tried again; across drives it is copied, then
    the original removed."""
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except OSError as error:
            if _cross_drive(error):
                break
            if attempt == 5:
                raise
            time.sleep(0.25 * (attempt + 1))
    if os.path.isdir(src) and not os.path.islink(src):
        shutil.copytree(src, dst, ignore=_IGNORE)
        shutil.rmtree(src, ignore_errors=True)
    else:
        shutil.copy2(src, dst)
        os.remove(src)


def _entries(folder):
    """What an update moves in the add-on folder: everything but KEEP and the start-up files."""
    return [n for n in os.listdir(folder) if n not in KEEP and n not in BOOT]


def _set_aside(path):
    """Moves a folder out of the way at once (a rename); cleanup_set_aside() deletes it later, after the GUI is up,
    so a start never waits for a big delete."""
    path = long_path(path)
    if not os.path.lexists(path):
        return
    d = long_path(updates_dir())
    try:
        os.replace(path, os.path.join(d, "discard-%d-%s" % (int(time.time() * 1000), os.path.basename(path))))
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def cleanup_set_aside():
    """Deletes what _set_aside() moved away (a background thread of the running GUI calls this)."""
    d = long_path(updates_dir())
    try:
        names = os.listdir(d)
    except OSError:
        return
    for name in names:
        if name.startswith("discard-"):
            shutil.rmtree(os.path.join(d, name), ignore_errors=True)


def _move_out(addon, backup):
    """Phase 'out': the copy in use goes to backup (start-up files copied, everything else moved)."""
    os.makedirs(backup)
    for name in BOOT:
        if os.path.isfile(os.path.join(addon, name)):
            shutil.copy2(os.path.join(addon, name), os.path.join(backup, name))
    for name in _entries(addon):
        _move(os.path.join(addon, name), os.path.join(backup, name))


def _move_in(src, addon):
    """Phase 'in': the new copy moves into the add-on folder; its start-up files are copied over the old ones last."""
    for name in os.listdir(src):
        if name in KEEP or name in BOOT or name.endswith(".lck"):
            continue
        _move(os.path.join(src, name), os.path.join(addon, name))
    for name in BOOT:
        if os.path.isfile(os.path.join(src, name)):
            shutil.copy2(os.path.join(src, name), os.path.join(addon, name))


def _put_back(backup, phase, back_to=None):
    """Puts the copy kept in backup back after an update stopped in phase 'out' (old files still moving aside: the
    add-on's start-up files were never touched) or 'in' (new files moving in: they go to back_to, else are set aside)."""
    addon = long_path(ADDON_DIR)
    if phase != "out":
        if back_to:
            os.makedirs(back_to, exist_ok=True)
        else:
            back_to = os.path.join(long_path(updates_dir()), "discard-%d-new" % int(time.time() * 1000))
            os.makedirs(back_to)
        for name in _entries(addon):
            target = os.path.join(back_to, name)
            if os.path.lexists(target):
                _set_aside(target)
            _move(os.path.join(addon, name), target)
    for name in os.listdir(backup):
        if name in KEEP or name in BOOT:
            continue
        if os.path.lexists(os.path.join(addon, name)):
            continue            # phase 'out', cut off mid copy across drives: the original is still in the add-on
        _move(os.path.join(backup, name), os.path.join(addon, name))
    if phase != "out":
        for name in BOOT:
            if os.path.isfile(os.path.join(backup, name)):
                shutil.copy2(os.path.join(backup, name), os.path.join(addon, name))
    if not _complete(addon):
        raise RuntimeError("the add-on folder is still not complete")


def _complete(folder):
    return all(os.path.isfile(os.path.join(long_path(folder), n)) for n in ("InitGui.py",) + BOOT) and \
        os.path.isdir(os.path.join(long_path(folder), "swstyle"))


def stage_rollback():
    """Makes the previous copy the pending one, for the next start (moved, not copied: the copy it replaces becomes
    the new way back). Returns its tag, or '' if there is none."""
    tag = previous_tag()
    if not tag:
        return ""
    d = long_path(updates_dir())
    staged = os.path.join(d, "staged")
    _set_aside(staged)
    _move(os.path.join(d, "previous", "tree"), staged)
    _write("pending.json", {"tag": tag, "version": package_version(staged), "rollback": True})
    return tag


def pending():
    """What the next start puts in place ({'tag', 'version', 'rollback'}), or None."""
    p = _read("pending.json")
    if p and os.path.isdir(os.path.join(long_path(updates_dir()), "staged")):
        return p
    return None


def _keep_way_back(staged):
    """A staged rollback that is not used goes back to previous/tree, so Go Back stays possible."""
    d = long_path(updates_dir())
    tree = os.path.join(d, "previous", "tree")
    if os.path.isdir(staged) and not os.path.exists(tree):
        os.makedirs(os.path.dirname(tree), exist_ok=True)
        _move(staged, tree)


def cancel_pending():
    """Drops a staged update that was not put in place yet. True when there was one."""
    d = long_path(updates_dir())
    p = _read("pending.json")
    had = os.path.isfile(os.path.join(d, "pending.json"))
    _remove("pending.json")
    staged = os.path.join(d, "staged")
    if p and p.get("rollback"):
        try:
            _keep_way_back(staged)
        except OSError:
            pass
    _set_aside(staged)
    return had


def _finish(mark):
    """Phase 'done' (r7, F1): the new copy is in place; backup-now becomes the way back (previous/tree), the records
    are written, and the mark goes last. Safe to run again after a stop at any point: it only ever moves forward."""
    d = long_path(updates_dir())
    backup = os.path.join(d, "backup-now")
    prev = os.path.join(d, "previous")
    if os.path.isdir(backup):
        _set_aside(prev)
        os.makedirs(prev)
        _move(backup, os.path.join(prev, "tree"))
    _write("previous.json", {"tag": mark.get("from", "")})
    _write("installed.json", {"tag": mark.get("to") or package_version()})
    if mark.get("rollback"):
        _remove("trial.json")
    elif _read("trial.json") is None or (_read("trial.json") or {}).get("to") != mark.get("to", ""):
        _write("trial.json", {"to": mark.get("to", ""), "from": mark.get("from", ""), "starts": 0, "at": time.time()})
    _remove("applying.json")


def restore_unfinished():
    """r3 (M1): when a start finds an update that stopped half way (applying.json is still there: FreeCAD was closed
    or crashed mid update, or the restore failed too), the kept copy goes back. Runs first at every start. Never
    raises. Returns True when it restored."""
    d = long_path(updates_dir())
    mark = _read("applying.json")
    backup = os.path.join(d, "backup-now")
    if not mark:
        return False
    if mark.get("phase") == "done":       # r7 (F1): the new copy was already in place: finish, never undo
        try:
            _finish(mark)
            return True
        except Exception as error:
            try:
                mark["restore_error"] = str(error)
                _write("applying.json", mark)
            except OSError:
                pass
            return False
    try:
        if not os.path.isdir(backup):
            raise RuntimeError("the kept copy %s is missing" % backup)
        _put_back(backup, mark.get("phase", "in"))
        _set_aside(backup)
        _remove("applying.json")
        _write("last.json", {"ok": False, "from": mark.get("from", ""), "to": mark.get("to", ""), "at": time.time(),
                             "rollback": False, "auto": False, "shown": False, "restored": True,
                             "error": "the last update stopped half way%s; the version you had was put back"
                                      % (" (%s)" % mark["error"] if mark.get("error") else "")})
        return True
    except Exception as error:
        try:
            mark["restore_error"] = str(error)
            _write("applying.json", mark)
        except OSError:
            pass
        return False


def other_freecad_running():
    """r3 (M3): the pid of another live FreeCAD window that runs this add-on (from running/<pid>), else 0."""
    folder = os.path.join(long_path(updates_dir()), "running")
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    for name in names:
        try:
            pid = int(name)
        except ValueError:
            continue
        if pid == os.getpid():
            continue
        if _alive(pid):
            return pid
        try:
            os.remove(os.path.join(folder, name))       # left by a FreeCAD that crashed
        except OSError:
            pass
    return 0


def _alive(pid):
    """True while pid runs and looks like FreeCAD (a reused pid of another program does not hold an update)."""
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not (k.GetExitCodeProcess(h, ctypes.byref(code)) and code.value == 259):      # STILL_ACTIVE
                return False
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(1024)
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return "freecad" in os.path.basename(buf.value).lower()
            return True
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            cmd = f.read().lower()
        return b"freecad" in cmd or b"apprun" in cmd         # r4: only FreeCAD (an AppImage runs as AppRun)
    except OSError:
        return True


def mark_running(on=True):
    """InitGui marks this GUI process as running the add-on (removed when FreeCAD quits)."""
    folder = os.path.join(long_path(updates_dir()), "running")
    path = os.path.join(folder, str(os.getpid()))
    try:
        if on:
            os.makedirs(folder, exist_ok=True)
            open(path, "w").close()
        else:
            os.remove(path)
    except OSError:
        pass


def apply_pending():
    """At start-up: a staged update (or rollback) moves into this folder; any failure puts the old files back.
    Never raises. Folders are moved, not copied (r5), so this takes about a second, not minutes. applying.json
    (with the phase) is written before the first file moves, so a start after a crash or a forced stop finishes
    the restore (restore_unfinished)."""
    d = long_path(updates_dir())
    pend = _read("pending.json")
    staged = os.path.join(d, "staged")
    if not pend:
        return None
    other = other_freecad_running()
    unfinished = _read("applying.json")
    if other or unfinished:
        # r3 (M3): never replace the files under another open FreeCAD window; r5: nor while an earlier update is
        # still to be undone (its backup is the only good copy). Tried again at the next start.
        why = ("another FreeCAD window (process %d) is still open; close every FreeCAD window and start FreeCAD "
               "again to finish the update" % other) if other else \
            ("the last update's final step could not be finished yet (%s); the earlier version is kept in %s"
             % (unfinished.get("restore_error", "?"), os.path.join(updates_dir(), "backup-now"))
             if unfinished.get("phase") == "done" else
             "an earlier update could not be undone yet (%s); the kept copy is in %s"
             % (unfinished.get("restore_error", "?"), os.path.join(updates_dir(), "backup-now")))
        result = {"ok": False, "waiting": True, "from": installed_tag(), "to": pend.get("tag", ""), "at": time.time(),
                  "rollback": bool(pend.get("rollback")), "auto": bool(pend.get("auto")), "shown": False,
                  "error": why}
        try:
            _write("last.json", result)
        except OSError:
            pass
        return result
    old_tag = installed_tag()
    result = {"ok": False, "from": old_tag, "to": pend.get("tag", ""), "at": time.time(),
              "rollback": bool(pend.get("rollback")), "auto": bool(pend.get("auto")), "shown": False, "error": ""}
    addon = long_path(ADDON_DIR)
    backup = os.path.join(d, "backup-now")
    keep_backup = False
    phase = ""
    root = None
    settled = False         # a forced stop (no except-clause runs) leaves backup-now for restore_unfinished()
    t0 = time.time()
    try:
        os.remove(os.path.join(d, "pending.json"))          # one try only: a failing update must not loop
        if install_kind() == "git" and not pend.get("rollback"):
            raise RuntimeError("this copy is an Addon Manager git install: update it in Tools > Add-Ins... > Addon Manager...")
        root = addon_root(staged)
        if not root or not os.path.isdir(os.path.join(root, "swstyle")) or not _complete(root):
            raise RuntimeError("the downloaded copy is not complete")
        if package_name(root) not in ("", "FreeWorks"):
            raise RuntimeError("the downloaded copy is not this add-on")
        _set_aside(backup)
        mark = {"from": old_tag, "to": pend.get("tag", ""), "at": time.time(), "phase": "out",
                "rollback": bool(pend.get("rollback"))}
        _write("applying.json", mark)
        phase = "out"
        _move_out(addon, backup)
        if not _complete(backup):
            raise RuntimeError("the copy of the version in use is not complete; nothing was changed")
        mark["phase"] = "in"
        _write("applying.json", mark)
        phase = "in"
        _move_in(root, addon)
        if not _complete(addon):
            raise RuntimeError("the add-on is not complete after the update")
        # r7 (F1): the new copy is in place. From here on the update counts as done whatever happens: the mark
        # says "done" BEFORE the copy that was in use becomes the way back, so a failure or a stop in this last
        # step is finished (never undone) by restore_unfinished() at the next start, and never blocks updates.
        mark["phase"] = "done"
        mark["rollback"] = bool(pend.get("rollback"))
        _write("applying.json", mark)
        phase = "done"
        try:
            _finish(mark)
        except Exception as error:
            keep_backup = True
            result["note"] = ("the update is in place; keeping the earlier version as the way back did not work yet "
                              "(%s), so it is in %s and the next start tries again" % (error, backup))
        result["ok"] = True
        settled = True
    except Exception as error:
        settled = True
        result["error"] = str(error)
        if phase in ("out", "in"):
            try:
                _put_back(backup, phase, back_to=root)
                _remove("applying.json")
            except Exception as again:
                keep_backup = True               # restore_unfinished() tries again at the next start
                try:
                    _write("applying.json", {"from": old_tag, "to": pend.get("tag", ""), "at": time.time(),
                                             "phase": phase, "error": str(error), "restore_error": str(again)})
                except OSError:
                    pass
                result["error"] = ("%s; putting the old files back also failed (%s), so the next start tries "
                                   "again from %s" % (error, again, backup))
        result["backup_kept"] = keep_backup
    if settled:
        if not keep_backup:
            _set_aside(backup)
        if pend.get("rollback") and not result["ok"] and root:
            try:
                _keep_way_back(root)            # a failed Go Back keeps the way back
            except OSError:
                pass
        _set_aside(staged)
    result["seconds"] = round(time.time() - t0, 2)
    try:
        _write("last.json", result)
    except OSError:
        pass
    return result


# ------------------------------------------------------------------ a broken update undoes itself
def gui_starting():
    """InitGui, before the interface loads: counts a GUI start of a freshly updated copy."""
    trial = _read("trial.json")
    if trial is not None:
        trial["starts"] = int(trial.get("starts", 0)) + 1
        _write("trial.json", trial)


def gui_started():
    """InitGui, after the interface loaded: the update works, so it is no longer on trial."""
    _remove("trial.json")


def recover_if_broken():
    """At start-up, before apply_pending(): when the GUI of an updated copy failed to come up FAILED_STARTS
    times in a row, the copy kept from before the update is staged (apply_pending() puts it back right after).
    Returns the tag it goes back to, or ''. Never raises."""
    try:
        trial = _read("trial.json")
        if not trial or int(trial.get("starts", 0)) < FAILED_STARTS or not previous_tag():
            return ""
        _remove("trial.json")
        tag = stage_rollback()
        if tag:
            p = _read("pending.json") or {}
            p["auto"] = True
            _write("pending.json", p)
        return tag
    except Exception:
        return ""


def last_result(mark_shown=False):
    """The outcome of the last apply_pending() that was not shown yet, else None."""
    rec = _read("last.json")
    if not rec or rec.get("shown"):
        return None
    if mark_shown:
        rec["shown"] = True
        try:
            _write("last.json", rec)
        except OSError:
            pass
    return rec
