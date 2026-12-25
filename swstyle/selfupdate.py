# SPDX-License-Identifier: LGPL-2.1-or-later
"""Software update for the add-on itself (updater053).

At every start, a few seconds after the window is up, a background thread asks GitHub for the latest stable
release of PlasticBuild/FreeWorks (pre-releases and drafts are never offered). When it is newer than the copy in
use, and once FreeCAD is not busy (no open dialog, menu or PropertyManager), a box shows the installed and the
available version with Install Update and Later. Nothing is downloaded or installed unless Install Update is
clicked.

Install Update downloads the release's FreeWorks-<version>.zip, checks its SHA-256 against GitHub's checksum
(and the .sha256 file published with it), checks that the zip holds this add-on at that version, and stages it.
fwupdate_boot puts it in place at the next start, before any of the add-on loads; the copy in use is kept for
Go Back. FreeCAD's own settings, the user's files and open documents are never touched; Restart Now closes
FreeCAD the normal way, so it asks to save changed documents first.

Help > Check for Updates shows the same facts on demand, with an offline / error state that says what to do.

An Addon Manager git install (Mod/FreeWorks/.git) is not overwritten: Install Update opens the Addon Manager.

Settings (Mod/FreeWorks): UpdateCheck (on by default), UpdateRepo (empty = PlasticBuild/FreeWorks), UpdateToken
(private repositories only), UpdateSkipTag (Don't remind me about this version), UpdateLastCheck,
UpdateLastResult. No check runs while UpdateCheck is off, or when FREEWORKS_NO_NET or FREEWORKS_NO_UPDATE_CHECK is
set. Test-only environment: FREEWORKS_UPDATE_API (a local fake GitHub), FREEWORKS_UPDATES_DIR,
FREEWORKS_UPDATE_DELAY_MS, FREEWORKS_UPDATE_TEST_ANSWERS (comma list answering the boxes instead of a person).
"""
import json
import os
import queue
import shutil
import sys
import threading
import time

import FreeCAD as App

try:
    import FreeCADGui as Gui
    from PySide import QtCore, QtGui, QtWidgets
except ImportError:
    Gui = None

import fwupdate_boot as boot
from . import extupdate, paths

def _startq():
    """startq-follow: the add-on's one queue for delayed calls (one timer, not one per call)."""
    from . import startq
    return startq


DEFAULT_REPO = "PlasticBuild/FreeWorks"
TITLE = "FreeWorks Update"
_jobs = queue.Queue()
_state = {"timer": None, "busy": set(), "download": None, "last": None}
asked = []                  # (title, text, buttons, answer) of every box, for checks
_OPEN = []


# ------------------------------------------------------------------ settings
def enabled():
    """The automatic check at start-up (Help > Check for Updates works either way)."""
    if os.environ.get("FREEWORKS_NO_UPDATE_CHECK", "") not in ("", "0"):
        return False
    return paths.params().GetBool("UpdateCheck", True)


def set_enabled(on):
    paths.params().SetBool("UpdateCheck", bool(on))


def repo():
    return paths.params().GetString("UpdateRepo", "").strip().strip("/") or DEFAULT_REPO


def token():
    return paths.params().GetString("UpdateToken", "").strip()


def skip_tag():
    return paths.params().GetString("UpdateSkipTag", "")


def _set(key, value):
    paths.params().SetString(key, str(value))


def releases_page():
    return "https://github.com/%s/releases" % repo()


def installed():
    return boot.installed_tag() or "unknown"


# ------------------------------------------------------------------ the check (worker thread: no Qt here)
def latest_release(repo_name=None, tok=None):
    """The latest stable release: {'tag', 'title', 'notes', 'page', 'date', 'assets', 'zip'}. Raises UpdateError."""
    repo_name = repo_name or repo()
    extupdate.TOKEN = token() if tok is None else tok
    try:
        rel = extupdate._json("%s/repos/%s/releases/latest" % (extupdate.API, repo_name))
    finally:
        extupdate.TOKEN = ""
    if not rel or not rel.get("tag_name"):
        raise extupdate.UpdateError("%s has no published release yet" % repo_name)
    return {"repo": repo_name, "kind": "release", "tag": rel["tag_name"], "title": rel.get("name") or rel["tag_name"],
            "notes": rel.get("body") or "", "page": rel.get("html_url") or releases_page(),
            "date": (rel.get("published_at") or "")[:10], "assets": extupdate._assets(rel),
            "zip": rel.get("zipball_url", "")}


def compare(latest_tag, have):
    """'newer' (offer it), 'current', 'ahead' (this copy is newer than the release) or 'differs'."""
    c = boot.compare_versions(latest_tag, have)
    if c is None:
        return "differs" if latest_tag and latest_tag != have else "current"
    return {1: "newer", 0: "current", -1: "ahead"}[c]


def check():
    """One check: {'state', 'installed', 'latest', 'info'}. Raises UpdateError (offline, refused, ...)."""
    if extupdate.network_off():
        raise extupdate.UpdateError("update checks are turned off for this run (FREEWORKS_NO_NET)")
    info = latest_release()
    have = installed()
    return {"state": compare(info["tag"], have), "installed": have, "latest": info["tag"], "info": info}


def pick_package(info):
    """(zip asset, checksum-file asset or None) of the release: FreeWorks-<version>.zip, never an -rc or Setup
    file. (None, None) when the release has none."""
    want = "FreeWorks-%s.zip" % info["tag"].lstrip("vV")
    assets = info.get("assets") or []
    zips = [a for a in assets if a["name"] == want] or [
        a for a in assets if a["name"].lower().startswith("freeworks-") and a["name"].lower().endswith(".zip")
        and boot.compare_versions(a["name"][10:-4], info["tag"]) == 0]
    if not zips:
        return None, None
    z = zips[0]
    side = [a for a in assets if a["name"] == z["name"] + ".sha256"]
    return z, (side[0] if side else None)


def _sidecar_sha(asset, limit=4096):
    """The hash in a published .sha256 file ('<64 hex>  name')."""
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".sha256")
    os.close(fd)
    try:
        extupdate._download(asset["url"], path, asset.get("sha256", ""), None, limit)
        with open(path, encoding="utf-8", errors="replace") as f:
            word = (f.read().split() or [""])[0].lower()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if len(word) != 64 or any(ch not in "0123456789abcdef" for ch in word):
        raise extupdate.UpdateError("the release's checksum file cannot be read")
    return word


def expected_sha(zip_asset, side_asset):
    """The SHA-256 the download must have: GitHub's digest and the published .sha256 file must agree; at least
    one of them must exist, or nothing is installed."""
    digest = (zip_asset.get("sha256") or "").lower()
    side = _sidecar_sha(side_asset) if side_asset else ""
    if digest and side and digest != side:
        raise extupdate.UpdateError("GitHub's checksum and the release's checksum file disagree; not installed")
    if not (digest or side):
        raise extupdate.UpdateError("this release has no checksum, so it is not installed automatically "
                                    "(download it by hand from the release page)")
    return digest or side


def _extract(zip_path, target):
    """Unpacks a zip; no entry may leave target (checked by name, so it also works on Windows long-path (extended) names, where
    realpath() would compare two spellings of the same folder)."""
    import zipfile
    with zipfile.ZipFile(zip_path) as z:
        for member in z.infolist():
            name = member.filename.replace("\\", "/")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if name.startswith("/") or ":" in name or ".." in parts:
                raise extupdate.UpdateError("unsafe path in the archive: %s" % member.filename)
        z.extractall(target)
    return target


class Cancelled(extupdate.UpdateError):
    pass


def _lock(d):
    path = os.path.join(d, "download.lock")
    try:
        if time.time() - os.path.getmtime(path) > 3 * 3600:      # left by a FreeCAD that was closed mid-download
            os.remove(path)
    except OSError:
        pass
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        raise extupdate.UpdateError("another FreeCAD window is downloading an update right now")
    return path


def wrong_freecad(root, version):
    """Why the FreeWorks in folder root can't run on the FreeCAD in use ("" = it can). FreeCAD leaves out an add-on whose
    package.xml asks for another FreeCAD, without a word to the user, so such an update is not installed."""
    if App.Metadata(os.path.join(root, "package.xml")).supportsCurrentFreeCAD():
        return ""
    have = [int(n) for n in App.Version()[:3]]
    least = boot._package_field("freecadmin", root)
    if least and boot.parse_version(least)[0] > tuple(have):
        return "FreeWorks %s needs FreeCAD %s or newer, and this is FreeCAD %s. Update FreeCAD first." \
            % (version, least, ".".join(map(str, have)))
    return "FreeWorks %s is not made for FreeCAD %s. Wait for a newer FreeWorks." % (version, ".".join(map(str, have)))


def stage(info, progress=None):
    """Downloads, verifies and stages info for the next start (pending.json is written last, so a partial copy is
    never applied). progress(done, total) may raise Cancelled. Returns the staged version."""
    if boot.install_kind() == "git":
        raise extupdate.UpdateError("this copy is an Addon Manager git install; update it in Tools > Add-Ins... > Addon Manager...")
    if not os.access(boot.ADDON_DIR, os.W_OK):
        raise extupdate.UpdateError("FreeCAD cannot write to %s; install the update by hand, or start FreeCAD "
                                    "as a user who can" % boot.ADDON_DIR)
    zip_asset, side_asset = pick_package(info)
    if zip_asset is None:
        raise extupdate.UpdateError("release %s has no FreeWorks-%s.zip to install; download it by hand from the "
                                    "release page" % (info["tag"], info["tag"].lstrip("vV")))
    d = boot.long_path(boot.updates_dir())      # r5: before the first use (a deep folder passes 260 characters)
    os.makedirs(d, exist_ok=True)
    size = int(zip_asset.get("size") or 0)
    free = shutil.disk_usage(d).free
    if size and free < size * 4:
        raise extupdate.UpdateError("not enough free disk space for the update (%d MB needed, %d MB free in %s)"
                                    % (size * 4 >> 20, free >> 20, d))
    lock = _lock(d)
    work = os.path.join(d, "download")
    archive = os.path.join(d, "download.zip")
    try:
        extupdate.TOKEN = token()
        try:
            want = expected_sha(zip_asset, side_asset)
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work)
            extupdate._download(zip_asset["url"], archive, want, progress, extupdate.MAX_BYTES)
        finally:
            extupdate.TOKEN = ""
        import zipfile
        if not zipfile.is_zipfile(archive):
            raise extupdate.UpdateError("the download is not a zip file")
        _extract(archive, work)
        root = boot.addon_root(work)
        if not root or not os.path.isdir(os.path.join(root, "swstyle")):
            raise extupdate.UpdateError("the download holds no complete copy of the add-on")
        if boot.package_name(root) != "FreeWorks":
            raise extupdate.UpdateError("the download is not the FreeWorks add-on")
        version = boot.package_version(root)
        if boot.compare_versions(version, info["tag"]) != 0:
            raise extupdate.UpdateError("the download says version %s, the release says %s; not installed"
                                        % (version or "?", info["tag"]))
        wrong = wrong_freecad(root, version)
        if wrong:
            raise extupdate.UpdateError(wrong)
        staged = os.path.join(d, "staged")
        boot._set_aside(staged)
        boot._move(root, staged)        # r5: a rename, not a second copy of the whole add-on
        boot._set_aside(os.path.join(staged, ".git"))
        boot._write("pending.json", {"tag": info["tag"], "version": version, "rollback": False})
        return version
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for path in (archive, lock):
            try:
                os.remove(path)
            except OSError:
                pass


# ------------------------------------------------------------------ background jobs (results come back on a QTimer)
def _run(name, fn, done):
    """Runs fn() on a thread; done(result, error_text) runs on the GUI thread. False when name is already busy."""
    if name in _state["busy"]:
        return False
    _state["busy"].add(name)

    def work():
        try:
            _jobs.put((name, done, fn(), ""))
        except Cancelled:
            _jobs.put((name, done, None, "cancelled"))
        except extupdate.UpdateError as error:
            _jobs.put((name, done, None, str(error)))
        except Exception as error:                     # anything else: said, never raised into the GUI
            _jobs.put((name, done, None, "%s: %s" % (type(error).__name__, error)))

    if _state["timer"] is None:
        _state["timer"] = QtCore.QTimer()
        _state["timer"].setInterval(200)
        _state["timer"].timeout.connect(_poll)
    _state["timer"].start()
    threading.Thread(target=work, daemon=True).start()
    return True


def _poll():
    _progress_tick()
    while True:
        try:
            name, done, result, error = _jobs.get_nowait()
        except queue.Empty:
            break
        _state["busy"].discard(name)
        try:
            done(result, error)
        except Exception as err:
            App.Console.PrintLog("FreeCAD update: %s\n" % err)
    if not _state["busy"] and _state["timer"] is not None:
        _state["timer"].stop()


def wait_idle(seconds=60.0):
    """Checks: pumps events until no job is running."""
    end = time.time() + seconds
    while _state["busy"] and time.time() < end:
        QtWidgets.QApplication.processEvents()
        _poll()
        time.sleep(0.02)
    _poll()
    return not _state["busy"]


# ------------------------------------------------------------------ boxes
def _parent():
    return Gui.getMainWindow() if Gui is not None else None


def _test_answer():
    answers = os.environ.get("FREEWORKS_UPDATE_TEST_ANSWERS", "")
    if not answers:
        return None
    used = _state.setdefault("answers_used", 0)
    items = [a.strip() for a in answers.split(",")]
    _state["answers_used"] = used + 1
    return items[used] if used < len(items) else "later"


def _box(text, buttons, default=0, icon=None, details="", check=None):
    """buttons: [(key, label, role)]. Returns (key clicked or '', check box ticked)."""
    answer = _test_answer()
    if answer is not None:
        keys = [b[0] for b in buttons]
        asked.append((TITLE, text, keys, answer))
        return (answer if answer in keys else ""), answer == "skip"
    msg = QtWidgets.QMessageBox(_parent())
    msg.setWindowTitle(TITLE)
    msg.setText(text)
    msg.setIcon(icon or QtWidgets.QMessageBox.Information)
    if details:
        msg.setDetailedText(details)
    box = None
    if check:
        box = QtWidgets.QCheckBox(check)
        msg.setCheckBox(box)
    made = [(key, msg.addButton(label, role)) for key, label, role in buttons]
    msg.setDefaultButton(made[default][1])
    msg.exec_()
    clicked = msg.clickedButton()
    key = next((k for k, b in made if b is clicked), "")
    asked.append((TITLE, text, [k for k, _ in made], key))
    return key, bool(box and box.isChecked())


def _ok(text, warn=False):
    _box(text, [("ok", "OK", QtWidgets.QMessageBox.AcceptRole)],
         icon=QtWidgets.QMessageBox.Warning if warn else None)


def _message(text, ms=15000):
    try:
        _parent().statusBar().showMessage(text, ms)
    except Exception:
        App.Console.PrintMessage("FreeCAD: %s\n" % text)


def _ui_busy():
    """True while the user is in the middle of something: a modal box, an open menu, a PropertyManager."""
    mw = _parent()
    if mw is None or not mw.isVisible():
        return True
    if QtWidgets.QApplication.activeModalWidget() is not None or QtWidgets.QApplication.activePopupWidget():
        return True
    try:
        if Gui.Control.activeDialog():
            return True
    except Exception:
        pass
    return False


def _when_ready(fn, tries=120):
    """Runs fn once FreeCAD is not busy, looking every 5 s for up to 10 minutes; after that only the status bar
    line stays (Help > Check for Updates still offers it)."""
    if not _ui_busy():
        fn()
    elif tries > 0:
        _startq().later(5000, lambda: _when_ready(fn, tries - 1))


# ------------------------------------------------------------------ the offer
def _notes(info, limit=4000):
    notes = (info.get("notes") or "").strip()
    return notes if len(notes) <= limit else notes[:limit].rstrip() + "\n..."


def _size_text(info):
    z, _ = pick_package(info)
    return (" (about %d MB)" % max(1, int(z["size"]) >> 20)) if z and z.get("size") else ""


def offer(res, manual=False):
    """The Install Update / Later box for a newer release. Returns the key clicked."""
    info = res["info"]
    git = boot.install_kind() == "git"
    text = ("A new version of the FreeWorks add-on for FreeCAD is available.\n\n"
            "Installed:  %s\nAvailable:  %s%s\n\n" % (res["installed"], info["tag"].lstrip("vV"),
                                                    ("   (released %s)" % info["date"]) if info.get("date") else ""))
    if git:
        text += ("This copy was installed by the Addon Manager with git, so it is updated there: Open Addon Manager, "
                 "pick FreeWorks and click Update.")
        buttons = [("addonmgr", "Open Addon Manager", QtWidgets.QMessageBox.AcceptRole),
                   ("later", "Later", QtWidgets.QMessageBox.RejectRole)]
    else:
        text += ("Install Update downloads it%s, checks it, and puts it in place the next time FreeCAD starts. "
                 "Your documents, files and settings are not changed, and the version you have now is kept so you "
                 "can go back." % _size_text(info))
        buttons = [("install", "Install Update", QtWidgets.QMessageBox.AcceptRole),
                   ("later", "Later", QtWidgets.QMessageBox.RejectRole)]
    if not manual:
        text += "\n\nTo stop these checks: Help > Check for Updates."
    key, skip = _box(text, buttons, details=_notes(info),
                     check=None if manual else "Don't remind me about this version")
    if skip and key != "install":
        _set("UpdateSkipTag", info["tag"])
    if key == "install":
        start_download(info)
    elif key == "addonmgr":
        open_addon_manager()
    return key


def open_addon_manager():
    try:
        Gui.runCommand("Std_AddonMgr", 0)
    except Exception as error:
        _ok("The Addon Manager could not be opened (%s). Use Tools > Add-Ins... and click Addon Manager..." % error, warn=True)


# ------------------------------------------------------------------ download, then restart
def _progress_tick():
    dl = _state.get("download")
    if not dl:
        return
    done, total = dl.get("done", 0), dl.get("total", 0)
    text = "Downloading update %s... %d MB" % (dl["tag"], done >> 20)
    if total:
        text += " of %d MB" % (total >> 20)
    if dl.get("shown") != text:
        dl["shown"] = text
        _message(text, 3000)
        for w in list(_OPEN):
            try:
                w.on_progress(done, total)
            except Exception:
                pass


def start_download(info):
    """Install Update: downloads and stages info in the background. False when a download already runs."""
    dl = {"tag": info["tag"].lstrip("vV"), "done": 0, "total": 0, "cancel": False}

    def progress(done, total):
        dl["done"], dl["total"] = done, total
        if dl["cancel"]:
            raise Cancelled("cancelled")

    if not _run("download", lambda: stage(info, progress), lambda r, e: _downloaded(info, r, e)):
        _message("An update is already being downloaded.")
        return False
    _state["download"] = dl
    _message("Downloading update %s..." % dl["tag"])
    for w in list(_OPEN):
        w.refresh()
    return True


def cancel_download():
    if _state.get("download"):
        _state["download"]["cancel"] = True


def _downloaded(info, version, error):
    _state["download"] = None
    for w in list(_OPEN):
        w.refresh()
    if error == "cancelled":
        _message("Update download cancelled.")
        return
    if error:
        _set("UpdateLastResult", "failed: %s" % error)
        _ok("The update to %s could not be downloaded, so nothing changed.\n\n%s\n\nYou can try again from "
            "Help > Check for Updates, or download it by hand from:\n%s"
            % (info["tag"].lstrip("vV"), error, info.get("page") or releases_page()), warn=True)
        return
    _set("UpdateLastResult", "staged %s" % version)
    _message("Update %s is ready. Restart FreeCAD to finish installing it." % version, 0)
    restart_prompt(version)


RESTART_TEXT = ("Version %s has been downloaded and checked. It is put in place when FreeCAD restarts.\n\n"
                "Restart Now closes FreeCAD the normal way (you are asked to save any changed documents), then "
                "starts it again once it has closed. Close any other FreeCAD windows too: the update waits until "
                "they are all closed.\n\n"
                "If something goes wrong: when the update cannot be put in place, the version you have now stays. "
                "Help > Check for Updates > Go Back returns to it later, and if FreeCAD fails to start twice in a "
                "row after the update, the previous version comes back by itself.")


def restart_prompt(version):
    key, _ = _box(RESTART_TEXT % version, [("restart", "Restart Now", QtWidgets.QMessageBox.AcceptRole),
                                           ("later", "Restart Later", QtWidgets.QMessageBox.RejectRole)])
    if key == "restart":
        restart()
    return key


def restart_command(pid, exe, args):
    """(program, arguments) of a small helper that waits until process pid has exited (at most 2 minutes), then
    starts exe with args (Windows: exe and args are handed over in this process's environment, which the helper
    inherits). r3 (M2): the new FreeCAD must not start while the old one is still writing its settings,
    and with "allow only one instance" on it would hand its arguments to the closing one and exit."""
    if os.name == "nt":
        # r6: the program and its arguments travel in environment variables, so the -Command text holds no quotes
        # and no paths: nothing in it needs escaping (the r5 PC run lost a quoted argument on the way). A single
        # -ArgumentList string is the child's command line as is (Windows quoting rules, list2cmdline).
        import subprocess
        os.environ["FREEWORKS_RESTART_EXE"] = exe
        os.environ["FREEWORKS_RESTART_ARGS"] = subprocess.list2cmdline([str(a) for a in args])
        cmd = ("$p = Get-Process -Id %d -ErrorAction SilentlyContinue; if ($p) { $p.WaitForExit(120000) | Out-Null }; "
               "$a = $env:FREEWORKS_RESTART_ARGS; "
               "if ($a) { Start-Process -FilePath $env:FREEWORKS_RESTART_EXE -ArgumentList $a } "
               "else { Start-Process -FilePath $env:FREEWORKS_RESTART_EXE }" % int(pid))
        return "powershell.exe", ["-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", cmd]
    script = ('i=0; while kill -0 %d 2>/dev/null && [ "$i" -lt 240 ]; do sleep 0.5; i=$((i+1)); done; '
              'exec "$0" "$@"' % int(pid))
    return "/bin/sh", ["-c", script, exe] + list(args)


def _freecad_exe():
    return os.environ.get("APPIMAGE") or QtWidgets.QApplication.applicationFilePath()   # an AppImage's own path


def restart():
    """Closes FreeCAD (which asks to save changed documents) and starts it again once this process has exited.
    False when the close was cancelled: then nothing else happens and the update waits for the next start."""
    program, args = restart_command(os.getpid(), _freecad_exe(), QtWidgets.QApplication.arguments()[1:])
    if os.environ.get("FREEWORKS_UPDATE_TEST_ANSWERS"):
        _state["restarted"] = (program, args)    # checks never close the test window
        return True
    mw = _parent()
    if mw is None or not mw.close():
        _message("Restart cancelled. The update is put in place the next time FreeCAD starts.", 0)
        return False
    if not QtCore.QProcess.startDetached(program, args):
        # r4: no helper (powershell.exe or /bin/sh missing or blocked): start FreeCAD directly, as before r3
        if not QtCore.QProcess.startDetached(_freecad_exe(), QtWidgets.QApplication.arguments()[1:]):
            App.Console.PrintWarning("FreeCAD could not start itself again: start it by hand to finish the update.\n")
    return True


def go_back(parent=None):
    """Go Back to Previous Version: stages the copy kept at the last update; applied at the next start."""
    tag = boot.previous_tag()
    if not tag:
        _ok("There is no earlier version to go back to.")
        return False
    key, _ = _box("Go back to version %s? It is put back the next time FreeCAD starts; the version you have now "
                  "is kept, so you can update again later." % tag.lstrip("vV"),
                  [("goback", "Go Back", QtWidgets.QMessageBox.AcceptRole),
                   ("cancel", "Cancel", QtWidgets.QMessageBox.RejectRole)],
                  default=1, icon=QtWidgets.QMessageBox.Question)
    if key != "goback":
        return False
    try:
        boot.stage_rollback()
    except Exception as error:
        _ok("Going back did not work, so nothing changed.\n\n%s" % error, warn=True)
        return False
    _message("Version %s comes back when FreeCAD restarts." % tag.lstrip("vV"), 0)
    restart_prompt(tag.lstrip("vV"))
    for w in list(_OPEN):
        w.refresh()
    return True


# ------------------------------------------------------------------ start-up
def _announce_applied():
    rec = boot.last_result(mark_shown=True)
    if not rec:
        return
    to = (rec.get("to") or "").lstrip("vV")
    if rec.get("waiting"):
        boot._write("last.json", dict(rec, shown=False))      # say it again at the start that finishes it
        _message("Update %s is waiting: close every other FreeCAD window, then start FreeCAD again." % to, 0)
        return
    if rec.get("ok") and rec.get("auto"):
        _ok("The update did not start correctly twice in a row, so FreeCAD went back to version %s.\n\n"
            "Please report this at https://github.com/%s/issues. Help > Check for Updates offers the update again."
            % (to, repo()), warn=True)
    elif rec.get("ok"):
        what = "went back to" if rec.get("rollback") else "was updated to"
        _message("The FreeWorks add-on %s version %s." % (what, to), 30000)
    else:
        _ok("The update to %s could not be put in place, so your version %s stays.\n\n%s"
            % (to, (rec.get("from") or "").lstrip("vV"), rec.get("error")), warn=True)


def _launch_result(res, error):
    _set("UpdateLastCheck", time.time())
    _state["last"] = (res, error)
    if error:
        App.Console.PrintLog("FreeCAD update check: %s\n" % error)      # offline at start-up: no box
        _set("UpdateLastResult", "error: %s" % error)
        return
    _set("UpdateLastResult", "%s %s" % (res["state"], res["latest"]))
    if res["state"] != "newer" or res["latest"] == skip_tag():
        return
    _message("FreeWorks %s is available: Help > Check for Updates." % res["latest"].lstrip("vV"), 0)
    _when_ready(lambda: offer(res) if not _state.get("download") and boot.pending() is None else None)


def start_up_check():
    """At every start: shows what the last start put in place, then checks (no box unless there is news)."""
    try:
        _announce_applied()
        p = boot.pending()
        if p:
            _message("Update %s is ready. Restart FreeCAD to finish installing it." % p.get("version", p.get("tag")), 0)
            return
        if not enabled() or extupdate.network_off():
            return
        _run("check", check, _launch_result)
    except Exception as error:
        App.Console.PrintLog("FreeCAD update check: %s\n" % error)


# ------------------------------------------------------------------ the Help menu row, whichever Help menu shows
ROW = "Check for Updates..."
_HELD = []


def _help_menus():
    mw = _parent()
    if mw is None:
        return []
    return [m for m in mw.findChildren(QtWidgets.QMenu) if m.title().replace("&", "").strip() == "Help"]


def ensure_help_row(menu):
    """Adds Check for Updates... above About in a Help menu that does not have it (FreeCAD's own Help menu, when the
    feature-based menus are off or not built in this window). The SOLIDWORKS-style Help menu lists it itself."""
    try:
        acts = menu.actions()
        if any(a.text().replace("&", "") == ROW for a in acts):
            return False
        QAction = getattr(QtGui, "QAction", None) or getattr(QtWidgets, "QAction")
        act = QAction(ROW, menu)
        act.setObjectName("FWCheckForUpdates")
        act.setToolTip("Shows the installed and the latest version and installs an update when you say so")
        act.triggered.connect(lambda *a: show_dialog())
        about = [a for a in acts if a.text().replace("&", "").startswith("About")]
        if about:
            menu.insertAction(about[0], act)
        else:
            menu.addAction(act)
        _HELD.append(act)
        return True
    except Exception as error:
        App.Console.PrintLog("FreeCAD update: Help menu row: %s\n" % error)
        return False


def hook_help_menus():
    for m in _help_menus():
        if not m.property("fwUpdateRow"):
            m.setProperty("fwUpdateRow", True)
            m.aboutToShow.connect(lambda m=m: ensure_help_row(m))
        ensure_help_row(m)


def install():
    """From InitGui: the check starts a few seconds after the window is up; nothing waits for the network."""
    if Gui is None:
        return
    _startq().later(3000, hook_help_menus)
    try:
        Gui.getMainWindow().workbenchActivated.connect(lambda *a: _startq().later(500, hook_help_menus))
    except Exception as error:
        App.Console.PrintLog("FreeCAD update: %s\n" % error)
    try:
        delay = int(os.environ.get("FREEWORKS_UPDATE_DELAY_MS", "6000"))
    except ValueError:
        delay = 6000
    _startq().later(delay, start_up_check)
    # r5: folders an update set aside are deleted in the background, never while FreeCAD starts
    threading.Thread(target=boot.cleanup_set_aside, name="FreeWorks update cleanup", daemon=True).start()


# ------------------------------------------------------------------ Help > Check for Updates
def _how_installed():
    if boot.install_kind() == "git":
        return "Addon Manager (git)"
    return "files (Addon Manager zip, installer or by hand)"


def explain(error):
    """Plain words and the next step for an error of check()."""
    low = error.lower()
    if "no answer from github" in low:
        return ("Could not reach GitHub. Check the internet connection (or a proxy or firewall), then click "
                "Check Again. You can also download updates by hand from the release page.")
    if "turned off for this run" in low:
        return "Update checks are turned off for this run (FREEWORKS_NO_NET is set)."
    return "The check did not work: %s" % error


class UpdateDialog(QtWidgets.QDialog if Gui is not None else object):
    def __init__(self, parent=None):
        super().__init__(parent or _parent())
        self.setObjectName("FWUpdateDialog")
        self.setWindowTitle("Check for Updates")
        self.res = None
        self.error = ""
        lay = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.have = QtWidgets.QLabel(installed())
        self.latest = QtWidgets.QLabel("-")
        self.how = QtWidgets.QLabel(_how_installed())
        self.where = QtWidgets.QLabel(str(boot.ADDON_DIR))
        self.where.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        form.addRow("Installed version:", self.have)
        form.addRow("Latest release:", self.latest)
        form.addRow("Installed as:", self.how)
        form.addRow("Folder:", self.where)
        lay.addLayout(form)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(420)
        lay.addWidget(self.status)
        self.bar = QtWidgets.QProgressBar()
        self.bar.setVisible(False)
        lay.addWidget(self.bar)
        self.auto = QtWidgets.QCheckBox("Check for updates every time FreeCAD starts")
        self.auto.setChecked(paths.params().GetBool("UpdateCheck", True))
        self.auto.toggled.connect(set_enabled)
        lay.addWidget(self.auto)
        row = QtWidgets.QHBoxLayout()
        self.buttons = {}
        for key, label, run in (("again", "Check Again", self.check),
                                ("install", "Install Update", self.install),
                                ("addonmgr", "Open Addon Manager", open_addon_manager),
                                ("cancel", "Cancel Download", cancel_download),
                                ("restart", "Restart Now", restart),
                                ("unstage", "Cancel Update", self.unstage),
                                ("goback", "Go Back...", self.go_back),
                                ("page", "Release Page", self.open_page),
                                ("close", "Close", self.close)):
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(lambda checked=False, run=run: run())
            self.buttons[key] = b
            row.addWidget(b)
        row.insertStretch(len(self.buttons) - 1, 1)
        lay.addLayout(row)
        self.refresh()

    # every button is shown only when it can do something (no dead controls)
    def refresh(self):
        p = boot.pending()
        dl = _state.get("download")
        newer = bool(self.res and self.res["state"] == "newer")
        git = boot.install_kind() == "git"
        self.have.setText(installed())
        show = {
            "again": not dl and "check" not in _state["busy"],
            "install": newer and not git and not dl and p is None,
            "addonmgr": newer and git,
            "cancel": bool(dl),
            "restart": p is not None and not dl,
            "unstage": p is not None and not dl,
            "goback": bool(boot.previous_tag()) and p is None and not dl,
            "page": True,
            "close": True,
        }
        for key, b in self.buttons.items():
            b.setVisible(show[key])
        self.buttons["goback"].setText("Go Back to %s..." % boot.previous_tag().lstrip("vV")
                                       if boot.previous_tag() else "Go Back...")
        self.bar.setVisible(bool(dl))
        if p is not None and not dl:
            what = "goes back to" if p.get("rollback") else "installs"
            self._say("Restart FreeCAD to finish: the next start %s version %s. Cancel Update keeps the version "
                      "you have now." % (what, (p.get("version") or p.get("tag") or "").lstrip("vV")))
        elif dl:
            self._say("Downloading version %s..." % dl["tag"])
        elif "check" in _state["busy"]:
            self._say("Checking GitHub for the latest release...")
        elif self.error:
            self._say(explain(self.error), warn=True)
        elif self.res:
            st, latest = self.res["state"], self.res["latest"].lstrip("vV")
            if st == "newer":
                self._say("Version %s is available. %s" % (latest, (
                    "This copy is a git install: Open Addon Manager, pick FreeWorks and click Update." if git else
                    "Install Update downloads and checks it%s; it is put in place when FreeCAD restarts."
                    % _size_text(self.res["info"]))))
            elif st == "ahead":
                self._say("Your version (%s) is newer than the latest release (%s). Nothing to install."
                          % (self.res["installed"], latest))
            elif st == "differs":
                self._say("The latest release is %s; this copy says %s. Use the release page to compare."
                          % (latest, self.res["installed"]))
            else:
                self._say("You have the latest version.")

    def _say(self, text, warn=False):
        self.status.setText(text)
        self.status.setStyleSheet("color: #c0392b;" if warn else "")

    def on_progress(self, done, total):
        self.bar.setVisible(True)
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(done * 1000 / total))
        else:
            self.bar.setRange(0, 0)

    def check(self):
        self.res, self.error = None, ""
        self.latest.setText("checking...")
        if not _run("check", check, self._checked):        # the start-up check is still out: ask again after it
            _startq().later(500, self.check)
        self.refresh()

    def _checked(self, res, error):
        _set("UpdateLastCheck", time.time())
        self.res, self.error = res, error
        self.latest.setText(res["latest"].lstrip("vV") if res else "unknown")
        _set("UpdateLastResult", ("error: %s" % error) if error else "%s %s" % (res["state"], res["latest"]))
        self.refresh()

    def install(self):
        if self.res and self.res["state"] == "newer":
            start_download(self.res["info"])

    def unstage(self):
        boot.cancel_pending()
        _message("The update was cancelled; the version you have now stays.")
        self.refresh()

    def go_back(self):
        go_back(self)
        self.refresh()

    def open_page(self):
        url = (self.res or {}).get("info", {}).get("page") if self.res else ""
        url = url or releases_page()
        if not os.environ.get("FREEWORKS_NO_BROWSER"):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
        _state["opened"] = url

    def closeEvent(self, event):
        if self in _OPEN:
            _OPEN.remove(self)
        super().closeEvent(event)


def show_dialog():
    """Help > Check for Updates: one window; it checks as soon as it opens."""
    for w in list(_OPEN):
        try:
            w.show()
            w.raise_()
            w.activateWindow()
            if not _state["busy"]:
                w.check()
            return w
        except RuntimeError:
            _OPEN.remove(w)
    w = UpdateDialog()
    _OPEN.append(w)
    w.show()
    w.check()
    return w


def check_now(parent=None):
    """Options > General > Software updates > Check for Updates Now."""
    return show_dialog()
